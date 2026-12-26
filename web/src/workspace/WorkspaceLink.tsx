import type { ComponentPropsWithoutRef } from "react";
import { navigate, readRoute } from "./routes";

export function WorkspaceLink({
  href,
  children,
  ...props
}: ComponentPropsWithoutRef<"a"> & { href: string }) {
  return (
    <a
      {...props}
      href={href}
      onClick={(event) => {
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey
        )
          return;
        event.preventDefault();
        const { page, params } = readRoute(href);
        navigate(page, params);
      }}
    >
      {children}
    </a>
  );
}
