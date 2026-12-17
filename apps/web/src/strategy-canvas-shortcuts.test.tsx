import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { canvasShortcutAction } from "./strategy-canvas-shortcuts";

afterEach(() => {
  document.getSelection()?.removeAllRanges();
  cleanup();
});

function mount() {
  const actions: ReturnType<typeof canvasShortcutAction>[] = [];
  render(
    <>
      <input aria-label="Draft name" />
      <div
        aria-label="Canvas"
        role="region"
        tabIndex={0}
        onKeyDown={(event) => {
          actions.push(canvasShortcutAction(event));
        }}
      >
        <div data-testid="node" className="react-flow__node" tabIndex={0}>
          <span>Workflow label</span>
          <button type="button">Inner node control</button>
        </div>
        <div data-testid="edge" className="react-flow__edge" tabIndex={0} />
        <div
          data-testid="editable"
          className="react-flow__node"
          contentEditable
          tabIndex={0}
        />
        <input aria-label="Canvas input" />
      </div>
    </>,
  );
  return { canvas: screen.getByRole("region", { name: "Canvas" }), actions };
}

test("only the focused canvas or a focused graph wrapper accepts either clipboard chord", () => {
  const { canvas, actions } = mount();
  canvas.focus();
  fireEvent.keyDown(canvas, { key: "C", ctrlKey: true });
  const node = screen.getByTestId("node");
  node.focus();
  fireEvent.keyDown(node, { key: "v", metaKey: true });
  const edge = screen.getByTestId("edge");
  edge.focus();
  fireEvent.keyDown(edge, { key: "c", metaKey: true });
  fireEvent.keyDown(canvas, { key: "v", ctrlKey: true }); // canvas is not focused
  for (const field of [
    screen.getByRole("button", { name: "Inner node control" }),
    screen.getByRole("textbox", { name: "Canvas input" }),
    screen.getByTestId("editable"),
  ]) {
    field.focus();
    fireEvent.keyDown(field, { key: "v", ctrlKey: true });
  }
  const outside = screen.getByRole("textbox", { name: "Draft name" });
  outside.focus();
  fireEvent.keyDown(outside, { key: "v", ctrlKey: true });
  expect(actions).toEqual(["copy", "paste", "copy", null, null, null, null]);
});

test("a shortcut ignores native text selection, composition, repeats, other modifiers and earlier prevention", () => {
  const { canvas, actions } = mount();
  canvas.focus();
  for (const extra of [
    { key: "x" },
    { ctrlKey: false },
    { metaKey: true },
    { altKey: true },
    { shiftKey: true },
    { repeat: true },
    { isComposing: true },
  ])
    fireEvent.keyDown(canvas, { key: "v", ctrlKey: true, ...extra });
  const blocked = new KeyboardEvent("keydown", {
    key: "c",
    ctrlKey: true,
    bubbles: true,
    cancelable: true,
  });
  blocked.preventDefault();
  fireEvent(canvas, blocked);
  const range = document.createRange();
  range.selectNodeContents(screen.getByText("Workflow label"));
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent.keyDown(canvas, { key: "c", ctrlKey: true });
  fireEvent.keyDown(canvas, { key: "v", metaKey: true });
  fireEvent.keyDown(canvas, { key: "z", ctrlKey: true });
  fireEvent.keyDown(canvas, { key: "z", metaKey: true, shiftKey: true });
  expect(selection.isCollapsed).toBe(false);
  expect(actions).toEqual(Array(12).fill(null));
});

test("canvas history accepts only the supported Control and Meta undo and redo chords", () => {
  const { canvas, actions } = mount();
  canvas.focus();
  for (const keydown of [
    { key: "z", ctrlKey: true },
    { key: "Z", metaKey: true },
    { key: "Z", ctrlKey: true, shiftKey: true },
    { key: "Z", metaKey: true, shiftKey: true },
    { key: "Y", ctrlKey: true },
    { key: "y", metaKey: true },
    { key: "y", ctrlKey: true, shiftKey: true },
    { key: "z", ctrlKey: true, metaKey: true },
    { key: "z", ctrlKey: true, altKey: true },
    { key: "z", ctrlKey: true, repeat: true },
    { key: "z", ctrlKey: true, isComposing: true },
    { key: "z" },
  ])
    fireEvent.keyDown(canvas, keydown);
  const field = screen.getByRole("textbox", { name: "Canvas input" });
  field.focus();
  fireEvent.keyDown(field, { key: "z", ctrlKey: true });
  const node = screen.getByTestId("node");
  node.focus();
  fireEvent.keyDown(node, { key: "z", ctrlKey: true });
  expect(actions).toEqual([
    "undo",
    "undo",
    "redo",
    "redo",
    "redo",
    null,
    null,
    null,
    null,
    null,
    null,
    null,
    null,
    "undo",
  ]);
});
