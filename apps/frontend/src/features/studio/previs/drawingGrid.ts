import type { KeyboardEvent } from "react";

/** Both pose pickers use three columns. Leave modified shortcuts to the editor. */
export function moveDrawingFocus(event: KeyboardEvent<HTMLButtonElement>, index: number) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const offset = { ArrowRight: 1, ArrowLeft: -1, ArrowUp: -3, ArrowDown: 3 }[event.key];
  if (offset === undefined) return;
  event.preventDefault();
  event.stopPropagation();
  const target = event.currentTarget.parentElement?.children.item(index + offset);
  if (target instanceof HTMLButtonElement) target.focus();
}
