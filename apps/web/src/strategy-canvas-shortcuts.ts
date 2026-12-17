import type { KeyboardEvent } from "react";

export function canvasShortcutAction(
  event: KeyboardEvent<HTMLDivElement>,
): "copy" | "paste" | "undo" | "redo" | null {
  if (
    event.defaultPrevented ||
    event.nativeEvent.isComposing ||
    event.repeat ||
    event.altKey ||
    event.ctrlKey === event.metaKey
  )
    return null;
  const key = event.key.toLowerCase();
  let action: "copy" | "paste" | "undo" | "redo";
  if (key === "z") action = event.shiftKey ? "redo" : "undo";
  else if (event.shiftKey) return null;
  else if (key === "c") action = "copy";
  else if (key === "v") action = "paste";
  else if (key === "y" && event.ctrlKey) action = "redo";
  else return null;

  const { currentTarget: canvas, target } = event;
  if (
    !(target instanceof Element) ||
    canvas.ownerDocument.activeElement !== target ||
    (target !== canvas &&
      (!canvas.contains(target) ||
        !target.matches(".react-flow__node, .react-flow__edge"))) ||
    target.closest(
      "input, textarea, select, button, a[href], [contenteditable], [role='textbox'], [role='combobox']",
    ) ||
    canvas.ownerDocument.getSelection()?.isCollapsed === false
  )
    return null;
  return action;
}
