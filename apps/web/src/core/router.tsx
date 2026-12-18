import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";

type NavigateOptions={replace?:boolean;state?:Record<string,unknown>};
type RouterValue = {
  path: string;
  search: URLSearchParams;
  navigate: (to: string, options?: NavigateOptions) => void;
};

const RouterContext = createContext<RouterValue | null>(null);

function readLocation(): string {
  return `${window.location.pathname}${window.location.search}`;
}

export function RouterProvider({ children }: { children: ReactNode }) {
  const [location, setLocation] = useState(readLocation);

  useEffect(() => {
    const onPop = () => setLocation(readLocation());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const navigate = useCallback((to: string, options?: NavigateOptions) => {
    let target: URL;
    try {
      target = new URL(to, window.location.origin);
    } catch {
      return;
    }
    if (target.origin !== window.location.origin) return;
    const normalized = `${target.pathname}${target.search}`;
    if (normalized === readLocation()) return;
    if (options?.replace) window.history.replaceState(options?.state ?? null, "", normalized);
    else window.history.pushState(options?.state ?? null, "", normalized);
    setLocation(normalized);
    window.scrollTo({ top: 0 });
  }, []);

  const value = useMemo<RouterValue>(() => {
    const url = new URL(window.location.origin + location);
    return { path: url.pathname, search: url.searchParams, navigate };
  }, [location, navigate]);

  return <RouterContext.Provider value={value}>{children}</RouterContext.Provider>;
}

export function useRouter(): RouterValue {
  const value = useContext(RouterContext);
  if (!value) throw new Error("RouterProvider is missing");
  return value;
}

export function matchPath(pattern: string, path: string): Record<string, string> | null {
  const patternParts = pattern.split("/").filter(Boolean);
  const pathParts = path.split("/").filter(Boolean);
  if (patternParts.length !== pathParts.length) return null;
  const params: Record<string, string> = {};
  for (let index = 0; index < patternParts.length; index += 1) {
    const expected = patternParts[index];
    const actual = pathParts[index];
    if (expected.startsWith(":")) {
      try {
        params[expected.slice(1)] = decodeURIComponent(actual);
      } catch {
        return null;
      }
    } else if (expected !== actual) {
      return null;
    }
  }
  return params;
}

export function Link({
  to,
  children,
  className,
  activeClassName,
  active,
  onClick,
  title,
  current,
}: {
  to: string;
  children: ReactNode;
  className?: string;
  activeClassName?: string;
  active?: boolean;
  onClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
  title?: string;
  current?: "page" | "step";
}) {
  const { navigate } = useRouter();
  return (
    <a
      href={to}
      title={title}
      aria-current={current}
      className={`${className ?? ""}${active && activeClassName ? ` ${activeClassName}` : ""}`}
      onClick={(event) => {
        if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
        onClick?.(event);
        if (event.defaultPrevented) return;
        event.preventDefault();
        navigate(to);
      }}
    >
      {children}
    </a>
  );
}

export function Redirect({ to }: { to: string }) {
  const { navigate } = useRouter();
  useEffect(() => {
    navigate(to, { replace: true });
  }, [navigate, to]);
  return null;
}
