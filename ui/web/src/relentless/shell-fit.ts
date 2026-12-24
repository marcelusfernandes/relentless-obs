// The affectUI App Shell ships three pieces of sample content that props cannot replace: the workspace menu, the
// account menu and the search box with its command menu (⌘K). The shell's file stays an unchanged copy of the pack,
// so they are switched off from outside, all in this file and in the last block of styles.ts.
import { useEffect } from "react";

const OFF = ".rl-app .ui-as-side__workspace, .rl-app .ui-as-side__search, .rl-app .ui-as-user-menu";

export function useShellFit(): void {
  // Out of the tab order and out of reach of assistive technology (the shell may draw them again, so on every render)
  useEffect(() => {
    for (const el of document.querySelectorAll<HTMLElement>(OFF)) el.inert = true;
  });
  // ⌘K / Ctrl+K would open the shell's sample command menu: the key never reaches the shell
  useEffect(() => {
    const swallow = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") e.stopPropagation();
    };
    window.addEventListener("keydown", swallow, true);
    return () => window.removeEventListener("keydown", swallow, true);
  }, []);
}
