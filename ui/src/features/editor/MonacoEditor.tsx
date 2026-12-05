// The Monaco implementation behind CodeEditor (lazy chunk). Markers come from findings mapped by
// pointerMap; `revealLine` moves the cursor to a finding and focuses the editor.
import Editor, { DiffEditor, type OnMount } from "@monaco-editor/react";
import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import type { TextEdit } from "@/features/glossary/picker/columnEdit";
import type {
  CodeEditorProps,
  DiffViewProps,
  EditorAssist,
  EditorSuggestion,
} from "./CodeEditor";
import { editorTheme, monaco } from "./monacoSetup";
import { useColorScheme } from "./useColorScheme";

const severityOf = {
  error: monaco.MarkerSeverity.Error,
  warning: monaco.MarkerSeverity.Warning,
  info: monaco.MarkerSeverity.Info,
} as const;

/** `text` with every Markdown control character escaped, so it renders literally. */
export function escapeMarkdown(text: string): string {
  return text.replace(/[\\`*_{}[\]()#+\-.!|<>~&]/g, String.raw`\$&`);
}

function plainMarkdown(text: string): monaco.IMarkdownString {
  return { value: escapeMarkdown(text), isTrusted: false, supportHtml: false };
}

/**
 * Registers `assist` as a completion and a hover provider for `language` that answer only for
 * `editor`'s own model (providers are global per language in Monaco). Accepting a suggestion runs
 * its `onAccept` through `acceptCommand`. Returns the disposer.
 */
export function registerAssist(
  editor: monaco.editor.IStandaloneCodeEditor,
  language: string,
  assist: EditorAssist,
  accepted: { current: EditorSuggestion[] },
  acceptCommand: string | null,
): () => void {
  const own = (model: monaco.editor.ITextModel) =>
    editor.getModel()?.uri.toString() === model.uri.toString();
  const completion = monaco.languages.registerCompletionItemProvider(language, {
    async provideCompletionItems(model, position) {
      if (!own(model)) return { suggestions: [] };
      const items = await assist.suggest(
        model.getValue(),
        model.getOffsetAt(position),
      );
      accepted.current = items;
      return {
        // Ask again on the next keystroke: the suggestions come from a search of the typed text.
        incomplete: true,
        suggestions: items.map((item, index) => {
          const start = model.getPositionAt(item.replace.offset);
          const end = model.getPositionAt(
            item.replace.offset + item.replace.length,
          );
          return {
            label: item.label,
            kind: monaco.languages.CompletionItemKind.Field,
            insertText: item.insertText,
            filterText: item.filterText,
            detail: item.detail,
            documentation:
              item.documentation === undefined
                ? undefined
                : plainMarkdown(item.documentation),
            range: new monaco.Range(
              start.lineNumber,
              start.column,
              end.lineNumber,
              end.column,
            ),
            command:
              item.onAccept && acceptCommand
                ? { id: acceptCommand, title: item.label, arguments: [index] }
                : undefined,
          };
        }),
      };
    },
  });
  const hover = monaco.languages.registerHoverProvider(language, {
    async provideHover(model, position) {
      if (!own(model)) return null;
      const text = await assist.hover(
        model.getValue(),
        model.getOffsetAt(position),
      );
      return text ? { contents: [plainMarkdown(text)] } : null;
    },
  });
  return () => {
    completion.dispose();
    hover.dispose();
  };
}

export default function MonacoEditor({
  value,
  onChange,
  language,
  readOnly = false,
  markers = [],
  height = "28rem",
  label,
  onSave,
  assist,
  ref,
}: Readonly<CodeEditorProps>) {
  const scheme = useColorScheme();
  const theme = useMemo(() => editorTheme(scheme), [scheme]);
  const editorRef = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
  const [mounted, setMounted] =
    useState<monaco.editor.IStandaloneCodeEditor | null>(null);
  const saveRef = useRef(onSave);
  const acceptedRef = useRef<EditorSuggestion[]>([]);
  const acceptCommandRef = useRef<string | null>(null);
  useEffect(() => {
    saveRef.current = onSave;
  }, [onSave]);

  useEffect(() => {
    if (!mounted || !assist) return;
    return registerAssist(
      mounted,
      language,
      assist,
      acceptedRef,
      acceptCommandRef.current,
    );
  }, [mounted, assist, language]);

  useImperativeHandle(ref, () => ({
    revealLine(line: number, column = 1) {
      const editor = editorRef.current;
      if (!editor) return;
      editor.revealLineInCenter(line);
      editor.setPosition({ lineNumber: line, column });
      editor.focus();
    },
    cursorOffset() {
      const editor = editorRef.current;
      const model = editor?.getModel();
      const position = editor?.getPosition();
      if (!model || !position) return null;
      return model.getOffsetAt(position);
    },
    applyEdit(edit: TextEdit) {
      const editor = editorRef.current;
      const model = editor?.getModel();
      if (!editor || !model) return;
      const start = model.getPositionAt(edit.offset);
      const end = model.getPositionAt(edit.offset + edit.length);
      // The stops on both sides make the edit one undo step of its own.
      editor.pushUndoStop();
      editor.executeEdits("dc-glossary", [
        {
          range: new monaco.Range(
            start.lineNumber,
            start.column,
            end.lineNumber,
            end.column,
          ),
          text: edit.text,
          forceMoveMarkers: true,
        },
      ]);
      editor.pushUndoStop();
      const caret = model.getPositionAt(edit.offset + edit.text.length);
      editor.setPosition(caret);
      editor.revealPositionInCenter(caret);
      editor.focus();
    },
  }));

  useEffect(() => {
    const model = editorRef.current?.getModel();
    if (!model) return;
    monaco.editor.setModelMarkers(
      model,
      "dc-findings",
      markers.map((marker) => ({
        startLineNumber: marker.line,
        startColumn: marker.column,
        endLineNumber: marker.endLine,
        endColumn: Math.max(marker.endColumn, marker.column + 1),
        severity: severityOf[marker.severity],
        message: marker.message,
      })),
    );
  }, [markers, value]);

  // Stable, so the wrapper never sees a new mount handler (it reads only refs and a setter).
  const onMount: OnMount = useCallback((editor) => {
    editorRef.current = editor;
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      saveRef.current?.();
    });
    // Keybinding 0: a command reachable only by id, run when a suggestion is accepted.
    acceptCommandRef.current = editor.addCommand(
      0,
      (_accessor: unknown, index: unknown) => {
        if (typeof index === "number") acceptedRef.current[index]?.onAccept?.();
      },
    );
    setMounted(editor);
  }, []);

  return (
    <Editor
      height={height}
      language={language}
      value={value}
      theme={theme}
      onChange={(next) => onChange?.(next ?? "")}
      onMount={onMount}
      options={{
        readOnly,
        ariaLabel: label,
        minimap: { enabled: false },
        fontSize: 13,
        scrollBeyondLastLine: false,
        tabSize: 2,
        automaticLayout: true,
        wordWrap: "on",
      }}
    />
  );
}

type DiffSide = Pick<
  monaco.editor.ICodeEditor,
  "getOption" | "updateOptions" | "onDidChangeConfiguration"
>;

/**
 * Keeps an accessible name on one side of a diff editor. Monaco's diff editor resets each side's
 * `ariaLabel` to "" on every later diff-level options update that does not repeat
 * `originalAriaLabel`/`modifiedAriaLabel` (for example its own layout changes), which left both
 * inputs unnamed (axe aria-input-field-name on /contracts/$contractId/diff). The listener is
 * disposed with the editor.
 */
export function nameDiffSide(editor: DiffSide, label: string): void {
  const apply = () => {
    if (!editor.getOption(monaco.editor.EditorOption.ariaLabel))
      editor.updateOptions({ ariaLabel: label });
  };
  apply();
  editor.onDidChangeConfiguration(apply);
}

export function MonacoDiff({
  original,
  modified,
  language,
  height = "32rem",
  originalLabel = "Before",
  modifiedLabel = "After",
}: Readonly<DiffViewProps>) {
  const scheme = useColorScheme();
  const theme = useMemo(() => editorTheme(scheme), [scheme]);
  return (
    <DiffEditor
      height={height}
      language={language}
      original={original}
      modified={modified}
      theme={theme}
      onMount={(diff) => {
        nameDiffSide(diff.getOriginalEditor(), originalLabel);
        nameDiffSide(diff.getModifiedEditor(), modifiedLabel);
      }}
      options={{
        // Each side's input needs an accessible name (axe aria-input-field-name): set at
        // construction here, and kept by nameDiffSide afterwards.
        originalAriaLabel: originalLabel,
        modifiedAriaLabel: modifiedLabel,
        readOnly: true,
        originalEditable: false,
        minimap: { enabled: false },
        fontSize: 13,
        automaticLayout: true,
        renderSideBySide: true,
      }}
    />
  );
}
