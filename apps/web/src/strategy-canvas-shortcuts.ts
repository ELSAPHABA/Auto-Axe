import type { KeyboardEvent } from "react";

export function canvasClipboardAction(
  event: KeyboardEvent<HTMLDivElement>,
): "copy" | "paste" | null {
  if (
    event.defaultPrevented ||
    event.nativeEvent.isComposing ||
    event.repeat ||
    event.altKey ||
    event.shiftKey ||
    event.ctrlKey === event.metaKey
  )
    return null;
  const key = event.key.toLowerCase();
  if (key !== "c" && key !== "v") return null;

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
  return key === "c" ? "copy" : "paste";
}
