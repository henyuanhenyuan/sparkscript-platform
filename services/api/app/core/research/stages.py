"""Navigation derived from evidence already saved for this product."""

from dataclasses import dataclass


def completed_discovery_report(report):
    # The previous collector stored a timestamp and an explicit empty warning list only for a clean report.
    # A timestamp on its own is also recorded after failed/partial upstream requests.
    legacy_clean = "searchSucceeded" not in report and report.get("collectedAt") and report.get("warnings") == []
    return bool((report.get("successfulSourceUrl") or report.get("sourceUrl")) and
                (report.get("importedAt") or report.get("searchSucceeded") or legacy_clean))


@dataclass(frozen=True)
class ResearchProgress:
    discovery: bool
    buyin: int
    points: bool
    category: bool
    reviewed: bool
    generated: bool
    # Kept because the stored overview facts still carry these keys; both are always false now.
    sales: bool = False
    partial_ranked: bool = False
    settlement_adopted: bool = False

    @classmethod
    def from_task(cls, task):
        report = (task.get("sourceReports") or {}).get("discovery") or {}
        last_import = task.get("lastImport") or {}
        buyin = max(len(task.get("buyin") or []), len(task.get("settlement") or []))
        # Each board independently validates its source, product and ranking metric.
        observed = bool(task.get("settlement") or report.get("leads") or completed_discovery_report(report) or
                        (last_import.get("stage") == "discovery" and last_import.get("received", 0) > 0) or
                        task.get("resolvedProductUrl") or task.get("manualSku"))
        samples = (task.get("discovery") or {}).get("total", 0)
        accepted = set(task.get("acceptedIds") or [])
        script_results = task.get("scriptResults")
        if "scriptResults" in task and isinstance(script_results, list):
            generated = accepted.issubset(row.get("benchmarkId") for row in script_results if isinstance(row, dict) and row.get("scriptId"))
        else:
            generated = bool(task.get("scriptId"))
        return cls(bool(observed or samples or task.get("discoveryPool") or buyin or task.get("points")), buyin,
                   bool(task.get("points")), bool((task.get("category") or "").strip()),
                   bool(task.get("reviewed") and accepted), bool(accepted and generated),
                   settlement_adopted=bool((task.get("settlementAnalysis") or {}).get("videos")))

    @property
    def analysis_ready(self):
        return self.buyin == 10 or self.partial_ranked or self.settlement_adopted

    def access(self):
        def gate(ready, reason, required):
            return {"ready": ready, "reason": reason, "nextRequired": None if ready else required}

        discovery = gate(True, "可以采集视频、查看线索和补充样本。", None)
        buyin = gate(self.discovery, ("已保存采集记录，可以读取本商品的百应成交金额（GMV）前十视频。" if self.sales else
                                    "已保存本商品的采集或导入记录，可以查百应近30天结算榜或精确 GMV 榜。") if self.discovery
                     else "请先完成一次商品视频采集，或导入本商品的发现证据。", "discovery")
        analysis = gate(self.analysis_ready or self.points, "已采用同商品结算榜作品原文，可以查看和重新提炼卖点。" if self.settlement_adopted
                        else f"已有 {self.buyin} 条百应 GMV 视频记录，可以核对已取得的研究视频原文。" if self.partial_ranked
                        else "已取得本商品同一份百应榜单的十条作品，可以提取口播并分析卖点。" if self.buyin == 10
                        else "可查看此前已保存的卖点分析。" if self.points
                        else f"百应成交金额（GMV）前十已有 {self.buyin}/10 条，请补齐本商品的官方视频排名。" if self.sales
                        else f"单份百应榜单已有 {self.buyin}/10 条同商品视频，请补齐结算榜或精确 GMV 榜的前十条作品。",
                        "buyin" if self.discovery else "discovery")
        if not self.points:
            benchmarks = gate(False, "请先从本次取得的视频提炼有原文证据的商品卖点。" if self.partial_ranked else
                              "请先从百应前十条视频提炼有原文证据的商品卖点。", "analysis" if analysis["ready"] else analysis["nextRequired"])
        elif not self.category:
            benchmarks = gate(False, "已提炼商品卖点，请补充商品品类后查找当期对标。", "analysis")
        else:
            benchmarks = gate(True, "已备齐卖点和品类，可以检索和筛选对标。", None)
        reviewed = self.reviewed and benchmarks["ready"]
        script = gate(reviewed, "已人工采用对标，可以生成脚本候选。" if reviewed
                      else "请在当期对标中完成人工筛选，至少采用一条视频。",
                      "benchmarks" if benchmarks["ready"] else benchmarks["nextRequired"])
        return {"discovery": discovery, "buyin": buyin, "analysis": analysis, "benchmarks": benchmarks, "script": script}

    def step(self):
        if self.reviewed and self.points and self.category:
            return "complete" if self.generated else "script"
        if self.points and self.category:
            return "benchmarks"
        if self.analysis_ready or self.points:
            return "analysis"
        return "buyin" if self.discovery else "discovery"