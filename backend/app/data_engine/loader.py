"""Dataset loading & validation (FR-DM-001..003, NFR-SEC-08)."""
from __future__ import annotations

import io
import os
import zipfile
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from ..core.errors import AppError

SUPPORTED = {"csv", "tsv", "txt", "xlsx", "parquet"}

# Magic bytes for format sniffing (extension alone is not trusted).
PARQUET_MAGIC = b"PAR1"
ZIP_MAGIC = b"PK\x03\x04"

MAX_XLSX_UNCOMPRESSED_RATIO = 100  # zip-bomb guard
MAX_XLSX_UNCOMPRESSED_BYTES = 1_000_000_000


@dataclass
class LoadOptions:
    encoding: str | None = None
    delimiter: str | None = None
    sheet_name: str | None = None
    header_row: int = 0
    missing_tokens: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "encoding": self.encoding,
            "delimiter": self.delimiter,
            "sheet_name": self.sheet_name,
            "header_row": self.header_row,
            "missing_tokens": self.missing_tokens,
        }


def detect_format(filename: str, head: bytes) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in SUPPORTED:
        raise AppError("UNSUPPORTED_FORMAT", f"Unsupported file extension '.{ext}'. Use CSV, XLSX or Parquet.")
    if ext == "parquet":
        if not head.startswith(PARQUET_MAGIC):
            raise AppError("FORMAT_MISMATCH", "File has .parquet extension but is not a Parquet file")
        return "parquet"
    if ext == "xlsx":
        if not head.startswith(ZIP_MAGIC):
            raise AppError("FORMAT_MISMATCH", "File has .xlsx extension but is not an Excel workbook")
        return "xlsx"
    # Text formats: reject obvious binaries.
    if head.startswith(PARQUET_MAGIC) or head.startswith(ZIP_MAGIC) or b"\x00" in head[:4096]:
        raise AppError("FORMAT_MISMATCH", "File looks binary but has a text (CSV) extension")
    return "csv"


Source = str | os.PathLike | io.BytesIO


def _size(src: Source) -> int:
    if isinstance(src, io.BytesIO):
        return len(src.getbuffer())
    return os.path.getsize(src)


def _rewind(src: Source) -> Source:
    if isinstance(src, io.BytesIO):
        src.seek(0)
    return src


def _guard_xlsx(src: Source) -> None:
    try:
        with zipfile.ZipFile(_rewind(src)) as zf:
            total = sum(i.file_size for i in zf.infolist())
    except zipfile.BadZipFile as e:
        raise AppError("PARSE_ERROR", "Excel file is corrupted") from e
    if total > MAX_XLSX_UNCOMPRESSED_BYTES or total > max(_size(src), 1) * MAX_XLSX_UNCOMPRESSED_RATIO:
        raise AppError("SUSPICIOUS_FILE", "Excel file expands to an unsafe size and was rejected")


def _decode_sample(data: bytes, encoding: str | None) -> tuple[str, str]:
    candidates = [encoding] if encoding else ["utf-8-sig", "utf-8", "cp950", "big5", "gb18030", "latin-1"]
    for enc in candidates:
        try:
            return data[:200_000].decode(enc), enc
        except UnicodeDecodeError as e:
            # A multi-byte character cut at the sample boundary is not a real decoding failure.
            if e.start >= min(len(data), 200_000) - 4:
                return data[: e.start].decode(enc), enc
            continue
        except LookupError:
            continue
    raise AppError("ENCODING_ERROR", "Could not decode the file; please specify an encoding")


def _sniff_delimiter(sample: str) -> str:
    lines = [ln for ln in sample.splitlines()[:20] if ln.strip()]
    best, best_score = ",", -1.0
    for d in [",", "\t", ";", "|"]:
        counts = [ln.count(d) for ln in lines]
        if not counts or counts[0] == 0:
            continue
        consistent = sum(1 for c in counts if c == counts[0]) / len(counts)
        score = consistent * counts[0]
        if score > best_score:
            best, best_score = d, score
    return best


def read_head(src: Source, n: int = 200_000) -> bytes:
    if isinstance(src, io.BytesIO):
        return bytes(src.getbuffer()[:n])
    with open(src, "rb") as f:
        return f.read(n)


def list_sheets(src: Source | bytes) -> list[str]:
    if isinstance(src, (bytes, bytearray)):
        src = io.BytesIO(src)
    _guard_xlsx(src)
    return list(pd.ExcelFile(_rewind(src), engine="openpyxl").sheet_names)


def load_source(src: Source, fmt: str, opts: LoadOptions) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Parse a file path (or in-memory buffer) into a DataFrame. Returns (df, resolved_options)."""
    if _size(src) == 0:
        raise AppError("EMPTY_FILE", "The uploaded file is empty")
    resolved = opts.as_dict()
    na_values = opts.missing_tokens or None
    try:
        if fmt == "parquet":
            df = pd.read_parquet(_rewind(src))
        elif fmt == "xlsx":
            sheets = list_sheets(src)
            sheet = opts.sheet_name or sheets[0]
            if sheet not in sheets:
                raise AppError("SHEET_NOT_FOUND", f"Sheet '{sheet}' not found", details={"sheets": sheets})
            df = pd.read_excel(_rewind(src), sheet_name=sheet, header=opts.header_row, engine="openpyxl", na_values=na_values)
            resolved["sheet_name"] = sheet
            resolved["available_sheets"] = sheets
        else:
            sample, enc = _decode_sample(read_head(src), opts.encoding)
            delim = opts.delimiter or _sniff_delimiter(sample)
            df = pd.read_csv(_rewind(src), encoding=enc, sep=delim, header=opts.header_row, na_values=na_values, low_memory=False)
            resolved["encoding"] = enc
            resolved["delimiter"] = delim
    except AppError:
        raise
    except MemoryError as e:
        raise AppError("FILE_TOO_LARGE_FOR_MEMORY", "Not enough memory to load this file", status_code=413) from e
    except Exception as e:  # parser errors -> safe message
        raise AppError("PARSE_ERROR", f"Could not parse file: {type(e).__name__}") from e

    if df.shape[1] == 0:
        raise AppError("EMPTY_FILE", "No columns were found in the file")
    df = normalize_columns(df)
    return df, resolved


def load_bytes(data: bytes, fmt: str, opts: LoadOptions) -> tuple[pd.DataFrame, dict[str, Any]]:
    return load_source(io.BytesIO(data), fmt, opts)


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Make column names unique, non-empty strings."""
    seen: dict[str, int] = {}
    new_cols = []
    for i, c in enumerate(df.columns):
        name = str(c).strip() or f"column_{i + 1}"
        if name.startswith("Unnamed: "):
            name = f"column_{i + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 0
        new_cols.append(name)
    df = df.copy()
    df.columns = new_cols
    # Parquet cannot store mixed-type object columns: coerce those to string.
    for c in df.columns:
        if df[c].dtype == object:
            types = {type(v) for v in df[c].dropna().head(5000)}
            if len(types) > 1:
                df[c] = df[c].map(lambda v: v if pd.isna(v) else str(v))
    return df
