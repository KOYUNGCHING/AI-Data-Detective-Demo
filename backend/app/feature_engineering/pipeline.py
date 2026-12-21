"""sklearn adapter: run a feature set *inside* the ML pipeline so stateful features are fit per training fold."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin

from ..data_engine.utils import is_numeric
from . import transforms as T


class FeaturePrep(BaseEstimator, TransformerMixin):  # type: ignore[misc]
    """fit: learn feature-set state on the training rows. transform: apply it, keep the model's
    input columns, expand remaining datetimes and normalise dtypes for the downstream ColumnTransformer."""

    def __init__(self, specs: list[dict[str, Any]] | None = None, keep_columns: list[str] | None = None) -> None:
        self.specs = specs
        self.keep_columns = keep_columns

    def fit(self, X: pd.DataFrame, y: Any = None) -> FeaturePrep:
        self.states_ = T.fit_feature_set(X, list(self.specs or []))
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        from ..ml.training import expand_datetimes  # local import: training imports this module

        out = T.transform_feature_set(X, list(self.specs or []), self.states_)
        # A fixed column list keeps every fold's output identical in shape (e.g. a one-hot category
        # that a fold never saw becomes an all-missing column, which the imputer then handles).
        keep = list(self.keep_columns or out.columns)
        out = out.reindex(columns=keep)
        # A one-hot category outside this fold's learned top-k simply means "not this category" → 0.
        prefixes = tuple(f"{s['name']}_" for s in (self.specs or []) if s["transform"] == "one_hot")
        for c in out.columns:
            if prefixes and c.startswith(prefixes) and out[c].isna().all():
                out[c] = 0
        out, _ = expand_datetimes(out)
        for c in out.columns:
            if not is_numeric(out[c]):
                out[c] = out[c].astype("object").where(out[c].notna(), np.nan)
        return out
