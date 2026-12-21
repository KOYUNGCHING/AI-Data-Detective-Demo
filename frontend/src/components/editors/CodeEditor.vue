<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api'
import 'monaco-editor/esm/vs/basic-languages/sql/sql.contribution'
import 'monaco-editor/esm/vs/basic-languages/python/python.contribution'
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker'
import { useTheme } from '@/stores/theme'

;(self as any).MonacoEnvironment ??= { getWorker: () => new EditorWorker() }

const props = defineProps<{ modelValue: string; language: 'sql' | 'python'; completions?: { label: string; detail?: string; kind?: 'table' | 'column' }[]; height?: string }>()
const emit = defineEmits<{ 'update:modelValue': [v: string]; run: [] }>()
const el = ref<HTMLDivElement | null>(null)
let editor: monaco.editor.IStandaloneCodeEditor | null = null
let provider: monaco.IDisposable | null = null

monaco.editor.defineTheme('detective', {
  base: 'vs-dark', inherit: true,
  rules: [{ token: 'keyword', foreground: 'b8a4d8' }, { token: 'string', foreground: '9cc7a8' }, { token: 'number', foreground: 'd4a0a6' }, { token: 'comment', foreground: '7d7787', fontStyle: 'italic' }],
  colors: { 'editor.background': '#1a1820', 'editor.lineHighlightBackground': '#28252e', 'editorLineNumber.foreground': '#625c6c', 'editorCursor.foreground': '#b8a4d8', 'editor.selectionBackground': '#4a4258' },
})
monaco.editor.defineTheme('detective-light', {
  base: 'vs', inherit: true,
  rules: [{ token: 'keyword', foreground: '735f94' }, { token: 'string', foreground: '3a7450' }, { token: 'number', foreground: '995560' }, { token: 'comment', foreground: '857e8e', fontStyle: 'italic' }],
  colors: { 'editor.background': '#faf9fb', 'editor.lineHighlightBackground': '#f1eef3', 'editorLineNumber.foreground': '#a59eae', 'editorCursor.foreground': '#735f94', 'editor.selectionBackground': '#dcd3e8' },
})
const theme = useTheme()
watch(() => theme.theme, t => monaco.editor.setTheme(t === 'light' ? 'detective-light' : 'detective'))

function registerCompletions() {
  provider?.dispose()
  provider = monaco.languages.registerCompletionItemProvider(props.language, {
    provideCompletionItems: (model, position) => {
      const w = model.getWordUntilPosition(position)
      const range = { startLineNumber: position.lineNumber, endLineNumber: position.lineNumber, startColumn: w.startColumn, endColumn: w.endColumn }
      return {
        suggestions: (props.completions ?? []).map(c => ({
          label: c.label, insertText: /^[A-Za-z_][A-Za-z0-9_]*$/.test(c.label) ? c.label : `"${c.label}"`, detail: c.detail, range,
          kind: c.kind === 'table' ? monaco.languages.CompletionItemKind.Struct : monaco.languages.CompletionItemKind.Field,
        })),
      }
    },
  })
}

onMounted(() => {
  if (!el.value) return
  editor = monaco.editor.create(el.value, {
    value: props.modelValue, language: props.language, theme: theme.theme === 'light' ? 'detective-light' : 'detective', automaticLayout: true, minimap: { enabled: false },
    fontFamily: 'IBM Plex Mono, monospace', fontSize: 13, scrollBeyondLastLine: false, tabSize: 2, padding: { top: 10 },
  })
  editor.onDidChangeModelContent(() => emit('update:modelValue', editor!.getValue()))
  editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => emit('run'))
  registerCompletions()
})
watch(() => props.completions, registerCompletions)
watch(() => props.modelValue, v => { if (editor && v !== editor.getValue()) editor.setValue(v) })
onBeforeUnmount(() => { provider?.dispose(); editor?.dispose() })
</script>

<template>
  <div ref="el" class="overflow-hidden rounded border border-line" :style="{ height: height ?? '240px' }" />
</template>
