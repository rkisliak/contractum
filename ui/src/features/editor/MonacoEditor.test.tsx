// MonacoEditor (the lazy chunk behind CodeEditor): findings become Monaco markers on the model,
// revealLine moves the cursor and focuses, Ctrl/Cmd+S calls the latest onSave and an emptied buffer
// reports "". MonacoDiff names both sides once mounted. The Monaco React wrapper and the Monaco
// setup are mocked at the module boundary (jsdom cannot run Monaco).
import { act, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CodeEditorHandle, EditorMarker } from "./CodeEditor";

type EditorProps = {
  value: string;
  height: string;
  theme: string;
  options: { readOnly: boolean; ariaLabel: string };
  onChange: (next: string | undefined) => void;
  onMount: (editor: unknown) => void;
};
type DiffProps = { onMount: (diff: unknown) => void; height: string };

type Provider = {
  provideCompletionItems?: (model: unknown, position: unknown) => unknown;
  provideHover?: (model: unknown, position: unknown) => unknown;
};

type Hoisted = {
  providers: { kind: string; language: string; provider: Provider }[];
  disposed: string[];
  editorProps: unknown[];
  diffProps: unknown[];
  setModelMarkers: ReturnType<typeof vi.fn>;
  mountWith: unknown;
};

const hoisted = vi.hoisted((): Hoisted => ({
  providers: [],
  disposed: [],
  editorProps: [],
  diffProps: [],
  setModelMarkers: vi.fn(),
  mountWith: null,
}));

vi.mock("@monaco-editor/react", async () => {
  const { useEffect } = await import("react");
  function Editor(props: EditorProps) {
    hoisted.editorProps.push(props);
    const { onMount } = props;
    useEffect(() => {
      if (hoisted.mountWith) onMount(hoisted.mountWith);
    }, [onMount]);
    return <div data-testid="editor" data-height={props.height} />;
  }
  function DiffEditor(props: DiffProps) {
    hoisted.diffProps.push(props);
    return <div data-testid="diff" data-height={props.height} />;
  }
  return { default: Editor, DiffEditor };
});
vi.mock("./monacoSetup", () => ({
  editorTheme: (scheme: string) => `dc-${scheme}`,
  monaco: {
    MarkerSeverity: { Error: 8, Warning: 4, Info: 2 },
    KeyMod: { CtrlCmd: 2048 },
    KeyCode: { KeyS: 49 },
    Range: class {
      constructor(
        public startLineNumber: number,
        public startColumn: number,
        public endLineNumber: number,
        public endColumn: number,
      ) {}
    },
    languages: {
      CompletionItemKind: { Field: 3 },
      registerCompletionItemProvider: (
        language: string,
        provider: Provider,
      ) => {
        hoisted.providers.push({ kind: "completion", language, provider });
        return { dispose: () => hoisted.disposed.push("completion") };
      },
      registerHoverProvider: (language: string, provider: Provider) => {
        hoisted.providers.push({ kind: "hover", language, provider });
        return { dispose: () => hoisted.disposed.push("hover") };
      },
    },
    editor: {
      EditorOption: { ariaLabel: 8 },
      setModelMarkers: hoisted.setModelMarkers,
    },
  },
}));

const { default: MonacoEditor, MonacoDiff } = await import("./MonacoEditor");

function lastEditorProps(): EditorProps {
  const props = hoisted.editorProps.at(-1);
  if (!props) throw new Error("Editor was not rendered");
  return props as EditorProps;
}

function fakeEditor(model: object | null = { id: "model" }) {
  const commands: (() => void)[] = [];
  const editor = {
    revealLineInCenter: vi.fn(),
    setPosition: vi.fn(),
    focus: vi.fn(),
    getModel: vi.fn(() => model),
    addCommand: vi.fn((_keys: number, run: () => void) => {
      commands.push(run);
    }),
  };
  return { editor, save: () => commands[0]?.() };
}

const marker: EditorMarker = {
  line: 2,
  column: 5,
  endLine: 2,
  endColumn: 5,
  severity: "warning",
  message: "Add a description.",
};

afterEach(() => {
  hoisted.providers.length = 0;
  hoisted.disposed.length = 0;
  hoisted.editorProps.length = 0;
  hoisted.diffProps.length = 0;
  hoisted.mountWith = null;
  hoisted.setModelMarkers.mockClear();
});

describe("MonacoEditor", () => {
  it("passes the value, height, label, read-only flag and light theme to Monaco", () => {
    render(
      <MonacoEditor value="a: 1" language="yaml" label="Document" readOnly />,
    );
    expect(screen.getByTestId("editor")).toHaveAttribute(
      "data-height",
      "28rem",
    );
    const props = lastEditorProps();
    expect(props.value).toBe("a: 1");
    expect(props.theme).toBe("dc-light");
    expect(props.options).toMatchObject({
      readOnly: true,
      ariaLabel: "Document",
    });
  });

  it("reports edits, an emptied buffer as an empty string, and tolerates no handler", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <MonacoEditor value="" language="json" label="Doc" onChange={onChange} />,
    );
    lastEditorProps().onChange("{}");
    lastEditorProps().onChange(undefined);
    expect(onChange.mock.calls).toEqual([["{}"], [""]]);
    rerender(<MonacoEditor value="" language="json" label="Doc" />);
    expect(() => {
      lastEditorProps().onChange("x");
    }).not.toThrow();
  });

  it("does nothing on revealLine before Monaco has mounted", () => {
    const ref = createRef<CodeEditorHandle>();
    render(<MonacoEditor ref={ref} value="" language="yaml" label="Doc" />);
    expect(() => {
      ref.current?.revealLine(3);
    }).not.toThrow();
    expect(hoisted.setModelMarkers).not.toHaveBeenCalled();
  });

  it("marks findings on the model and reveals a line once mounted", () => {
    const { editor } = fakeEditor();
    hoisted.mountWith = editor;
    const ref = createRef<CodeEditorHandle>();
    const { rerender } = render(
      <MonacoEditor ref={ref} value="a: 1" language="yaml" label="Doc" />,
    );
    // Markers are applied when the value or the findings change after mount.
    rerender(
      <MonacoEditor
        ref={ref}
        value="a: 1"
        language="yaml"
        label="Doc"
        markers={[marker, { ...marker, severity: "error", endColumn: 9 }]}
      />,
    );
    expect(hoisted.setModelMarkers).toHaveBeenLastCalledWith(
      { id: "model" },
      "dc-findings",
      [
        expect.objectContaining({
          startLineNumber: 2,
          startColumn: 5,
          // A zero-width range is widened to one character so it is visible.
          endColumn: 6,
          severity: 4,
          message: "Add a description.",
        }),
        expect.objectContaining({ endColumn: 9, severity: 8 }),
      ],
    );

    act(() => {
      ref.current?.revealLine(7);
    });
    expect(editor.revealLineInCenter).toHaveBeenCalledWith(7);
    expect(editor.setPosition).toHaveBeenCalledWith({
      lineNumber: 7,
      column: 1,
    });
    expect(editor.focus).toHaveBeenCalled();
    act(() => {
      ref.current?.revealLine(2, 4);
    });
    expect(editor.setPosition).toHaveBeenLastCalledWith({
      lineNumber: 2,
      column: 4,
    });
  });

  it("sets no markers while the editor has no model", () => {
    hoisted.mountWith = fakeEditor(null).editor;
    const { rerender } = render(
      <MonacoEditor value="a" language="yaml" label="Doc" />,
    );
    rerender(
      <MonacoEditor value="b" language="yaml" label="Doc" markers={[marker]} />,
    );
    expect(hoisted.setModelMarkers).not.toHaveBeenCalled();
  });

  it("binds Ctrl/Cmd+S to the latest onSave", () => {
    const fake = fakeEditor();
    hoisted.mountWith = fake.editor;
    const first = vi.fn();
    const second = vi.fn();
    const { rerender } = render(
      <MonacoEditor value="" language="yaml" label="Doc" onSave={first} />,
    );
    expect(fake.editor.addCommand).toHaveBeenCalledWith(
      2048 | 49,
      expect.any(Function),
    );
    rerender(
      <MonacoEditor value="" language="yaml" label="Doc" onSave={second} />,
    );
    fake.save();
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
    rerender(<MonacoEditor value="" language="yaml" label="Doc" />);
    expect(() => {
      fake.save();
    }).not.toThrow();
  });
});

describe("MonacoEditor handle edits", () => {
  // A one-line model: offset n is column n + 1.
  function editingEditor() {
    const model = {
      getOffsetAt: vi.fn((position: { column: number }) => position.column - 1),
      getPositionAt: vi.fn((offset: number) => ({
        lineNumber: 1,
        column: offset + 1,
      })),
    };
    const calls: string[] = [];
    const editor = {
      ...fakeEditor(model).editor,
      getPosition: vi.fn(() => ({ lineNumber: 1, column: 4 })),
      pushUndoStop: vi.fn(() => calls.push("stop")),
      executeEdits: vi.fn(() => calls.push("edit")),
      revealPositionInCenter: vi.fn(),
    };
    return { editor, calls };
  }

  it("reads the cursor offset from the model", () => {
    const { editor } = editingEditor();
    hoisted.mountWith = editor;
    const ref = createRef<CodeEditorHandle>();
    render(<MonacoEditor ref={ref} value="abc" language="yaml" label="Doc" />);
    expect(ref.current?.cursorOffset()).toBe(3);
  });

  it("applies an edit between two undo stops and moves the cursor after it", () => {
    const { editor, calls } = editingEditor();
    hoisted.mountWith = editor;
    const ref = createRef<CodeEditorHandle>();
    render(<MonacoEditor ref={ref} value="abc" language="yaml" label="Doc" />);
    act(() => ref.current?.applyEdit({ offset: 1, length: 1, text: "XYZ" }));
    expect(calls).toEqual(["stop", "edit", "stop"]);
    expect(editor.executeEdits).toHaveBeenCalledWith("dc-glossary", [
      {
        range: {
          startLineNumber: 1,
          startColumn: 2,
          endLineNumber: 1,
          endColumn: 3,
        },
        text: "XYZ",
        forceMoveMarkers: true,
      },
    ]);
    expect(editor.setPosition).toHaveBeenCalledWith({
      lineNumber: 1,
      column: 5,
    });
    expect(editor.revealPositionInCenter).toHaveBeenCalled();
    expect(editor.focus).toHaveBeenCalled();
  });

  it("has no cursor and applies nothing before Monaco has mounted", () => {
    const ref = createRef<CodeEditorHandle>();
    render(<MonacoEditor ref={ref} value="" language="yaml" label="Doc" />);
    expect(ref.current?.cursorOffset()).toBeNull();
    expect(() =>
      ref.current?.applyEdit({ offset: 0, length: 0, text: "x" }),
    ).not.toThrow();
  });
});

describe("MonacoEditor assist providers", () => {
  type Model = ReturnType<typeof textModel>;
  function textModel(uri: string, value = "name: cust") {
    return {
      uri: { toString: () => uri },
      getValue: () => value,
      getOffsetAt: (position: { column: number }) => position.column - 1,
      getPositionAt: (offset: number) => ({
        lineNumber: 1,
        column: offset + 1,
      }),
    };
  }
  function assistEditor(model: Model) {
    const commands: ((accessor: unknown, ...args: unknown[]) => void)[] = [];
    const editor = {
      ...fakeEditor(model).editor,
      addCommand: vi.fn(
        (
          _keys: number,
          run: (accessor: unknown, ...args: unknown[]) => void,
        ) => {
          commands.push(run);
          return `command-${String(commands.length)}`;
        },
      ),
    };
    return { editor, commands };
  }
  function provider(kind: string): Provider {
    const found = hoisted.providers.find((entry) => entry.kind === kind);
    if (!found) throw new Error(`no ${kind} provider`);
    return found.provider;
  }

  it("answers completion and hover for its own model only, with escaped text", async () => {
    const own = textModel("inmemory://own");
    const { editor, commands } = assistEditor(own);
    hoisted.mountWith = editor;
    const onAccept = vi.fn();
    const assist = {
      suggest: vi.fn(() =>
        Promise.resolve([
          {
            label: "customer_id",
            insertText: "customer_id",
            detail: "Customer ID",
            documentation: "The *id* <b>",
            replace: { offset: 6, length: 4 },
            onAccept,
          },
        ]),
      ),
      hover: vi.fn(() => Promise.resolve("A [link](x)")),
    };
    render(
      <MonacoEditor
        value="name: cust"
        language="yaml"
        label="Doc"
        assist={assist}
      />,
    );
    expect(
      hoisted.providers.map((entry) => [entry.kind, entry.language]),
    ).toEqual([
      ["completion", "yaml"],
      ["hover", "yaml"],
    ]);
    const position = { lineNumber: 1, column: 11 };
    const result = (await provider("completion").provideCompletionItems?.(
      own,
      position,
    )) as { suggestions: Record<string, unknown>[] };
    expect(assist.suggest).toHaveBeenCalledWith("name: cust", 10);
    expect(result.suggestions[0]).toMatchObject({
      label: "customer_id",
      kind: 3,
      insertText: "customer_id",
      detail: "Customer ID",
      documentation: {
        value: "The \\*id\\* \\<b\\>",
        isTrusted: false,
        supportHtml: false,
      },
      range: { startColumn: 7, endColumn: 11 },
      command: { id: "command-2", arguments: [0] },
    });
    // Accepting runs the suggestion's onAccept through the editor command.
    commands[1]?.(null, 0);
    expect(onAccept).toHaveBeenCalledTimes(1);
    commands[1]?.(null, "x");
    expect(onAccept).toHaveBeenCalledTimes(1);

    expect(await provider("hover").provideHover?.(own, position)).toEqual({
      contents: [
        { value: "A \\[link\\]\\(x\\)", isTrusted: false, supportHtml: false },
      ],
    });
    const other = textModel("inmemory://other");
    expect(
      await provider("completion").provideCompletionItems?.(other, position),
    ).toEqual({ suggestions: [] });
    expect(await provider("hover").provideHover?.(other, position)).toBeNull();
    expect(assist.suggest).toHaveBeenCalledTimes(1);
    expect(assist.hover).toHaveBeenCalledTimes(1);
  });

  it("gives no hover for an empty answer and no command without onAccept", async () => {
    const own = textModel("inmemory://own");
    hoisted.mountWith = assistEditor(own).editor;
    const assist = {
      suggest: () =>
        Promise.resolve([
          { label: "a", insertText: "a", replace: { offset: 0, length: 0 } },
        ]),
      hover: () => Promise.resolve(null),
    };
    render(
      <MonacoEditor value="" language="json" label="Doc" assist={assist} />,
    );
    const position = { lineNumber: 1, column: 1 };
    const result = (await provider("completion").provideCompletionItems?.(
      own,
      position,
    )) as { suggestions: Record<string, unknown>[] };
    expect(result.suggestions[0]?.command).toBeUndefined();
    expect(result.suggestions[0]?.documentation).toBeUndefined();
    expect(await provider("hover").provideHover?.(own, position)).toBeNull();
  });

  it("disposes the providers on unmount and when assist changes", () => {
    hoisted.mountWith = assistEditor(textModel("inmemory://own")).editor;
    const first = {
      suggest: () => Promise.resolve([]),
      hover: () => Promise.resolve(null),
    };
    const second = { ...first };
    const { rerender, unmount } = render(
      <MonacoEditor value="" language="yaml" label="Doc" assist={first} />,
    );
    // The previous test's editor is unmounted after this file's afterEach ran.
    hoisted.disposed.length = 0;
    rerender(
      <MonacoEditor value="" language="yaml" label="Doc" assist={second} />,
    );
    expect(hoisted.disposed).toEqual(["completion", "hover"]);
    expect(hoisted.providers).toHaveLength(4);
    unmount();
    expect(hoisted.disposed).toHaveLength(4);
  });

  it("registers nothing without assist", () => {
    hoisted.mountWith = assistEditor(textModel("inmemory://own")).editor;
    render(<MonacoEditor value="" language="yaml" label="Doc" />);
    expect(hoisted.providers).toEqual([]);
  });
});

describe("MonacoDiff", () => {
  it("names each side of the diff with the given labels when it mounts", () => {
    render(
      <MonacoDiff
        original="a"
        modified="b"
        language="yaml"
        height="10rem"
        originalLabel="Server copy"
        modifiedLabel="Your edits"
      />,
    );
    expect(screen.getByTestId("diff")).toHaveAttribute("data-height", "10rem");
    const side = () => ({
      getOption: vi.fn(() => ""),
      updateOptions: vi.fn(),
      onDidChangeConfiguration: vi.fn(),
    });
    const original = side();
    const modified = side();
    const props = hoisted.diffProps.at(-1) as DiffProps;
    props.onMount({
      getOriginalEditor: () => original,
      getModifiedEditor: () => modified,
    });
    expect(original.updateOptions).toHaveBeenCalledWith({
      ariaLabel: "Server copy",
    });
    expect(modified.updateOptions).toHaveBeenCalledWith({
      ariaLabel: "Your edits",
    });
  });
});
