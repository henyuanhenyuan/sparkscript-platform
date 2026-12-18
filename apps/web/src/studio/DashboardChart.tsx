import { Component, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { Loading } from "./shared";

class ChartBoundary extends Component<{ children: ReactNode; fallback?: ReactNode }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) {
      return <div>
        <p role="status">图表暂时无法显示，统计数值仍可查看。{" "}
          <button type="button" onClick={() => window.location.reload()}>重新加载页面</button>
        </p>
        {this.props.fallback}
      </div>;
    }
    return <Suspense fallback={<Loading />}>{this.props.children}</Suspense>;
  }
}

export function DashboardChart({ children, fallback, className }: {
  children: ReactNode;
  fallback?: ReactNode;
  className: string;
}) {
  const target = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    if (!target.current) return;
    if (typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setVisible(true);
        observer.disconnect();
      }
    }, { rootMargin: "100px" });
    observer.observe(target.current);
    return () => observer.disconnect();
  }, []);
  return <div ref={target} className={className}>
    {visible && <ChartBoundary fallback={fallback}>{children}</ChartBoundary>}
  </div>;
}
