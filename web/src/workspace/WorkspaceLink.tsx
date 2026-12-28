import type { ComponentPropsWithoutRef, MouseEvent } from "react";
import { navigate, readRoute } from "./routes";

/** Handle app routes from both the shell and embedded offline-capable reports.
 * Preserve the browser's native behavior for downloads, fragments and new tabs. */
export function followWorkspaceLink(event: MouseEvent<HTMLElement>) {
  if (
    event.defaultPrevented ||
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey ||
    !(event.target instanceof Element)
  )
    return;
  const anchor = event.target.closest("a");
  const href = anchor?.getAttribute("href");
  if (
    !anchor ||
    !href?.startsWith("?page=") ||
    href.includes("#") ||
    anchor.hasAttribute("download") ||
    anchor.target
  )
    return;
  event.preventDefault();
  const { page, params } = readRoute(href);
  navigate(page, params);
}

export function WorkspaceLink(
  props: ComponentPropsWithoutRef<"a"> & { href: string },
) {
  return <a {...props} onClick={followWorkspaceLink} />;
}
