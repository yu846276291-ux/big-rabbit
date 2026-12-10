"""Production status for the optional equity appendix; legacy collection has its own outcome."""

from dataclasses import dataclass, field
import json

from equity_pipeline import collect_range
from equity_quality import gate_summary, quality_gate
from equity_report import blocks
from equity_research import analyse
from equity_store import day_path, quality_path


@dataclass
class EquityRun:
    status: str = "skipped"
    collection: str = "未执行"
    analysis: str = "未执行"
    reasons: list = field(default_factory=list)
    used_archive: bool = False
    report_generated: bool = False

    def problem(self, reason, *, severe=False):
        if reason not in self.reasons:
            self.reasons.append(reason)
        if severe:
            self.status = "failed"
        elif self.status != "failed":
            self.status = "partial"

    def outputs(self, day):
        reason = "；".join(" ".join(msg.splitlines()) for msg in self.reasons)
        return dict(
            equity_status=self.status,
            target_date=str(day),
            equity_collection=self.collection,
            equity_analysis=self.analysis,
            equity_reason=reason or "无",
            used_archive=str(self.used_archive).lower(),
            report_generated=str(self.report_generated).lower(),
        )

    def collect(self, root, day, today, calendar, force, note):
        self.status = "complete"
        diagnostics = []
        try:
            prior = day_path(root, day).exists()
            failed = collect_range(
                root,
                [day],
                today,
                refresh=force,
                calendar=calendar,
                diagnostics=diagnostics,
            )
            self.used_archive = prior and (not force or bool(failed))
            self.collection = (
                "采集失败"
                if failed
                else "复用并检查归档"
                if prior and not force
                else "采集完成"
            )
            for msg in diagnostics:
                self.problem(msg)
            if failed:
                self.problem(
                    "逐股采集失败，待补采", severe=not day_path(root, day).exists()
                )
        except Exception as exc:
            self.collection = "采集异常"
            self.problem(f"逐股采集异常（{type(exc).__name__}）", severe=True)
        try:
            q = json.loads(quality_path(root, day).read_bytes())
            if q["date"] != str(day):
                raise ValueError("日期不符")
            gate = quality_gate(q)
            note(gate_summary(gate))
            for msg in gate["reasons"] + q["failures"]:
                self.problem(msg)
            if q.get("verification"):
                if gate["observed"] < gate["target"]:
                    self.problem(f"计划核验中有 {gate['target'] - gate['observed']} 只未取得读数")
                if q["missing"] or q["anomalies"]:
                    self.problem("个股行情存在缺失或异常")
                if q["index_coverage"] < 1:
                    self.problem("指数数据待补采")
                if q["industry_known"] < q["universe_count"]:
                    self.problem(
                        f"逐股行业归属缺失 {q['universe_count'] - q['industry_known']} 只"
                    )
                if day == today and q["turnover_known"] < q["active"]:
                    self.problem("当日换手率待补采")
        except Exception as exc:
            self.problem(f"逐股质量记录不可用（{type(exc).__name__}）")

    def research(self, root, day, calendar):
        try:
            if not day_path(root, day).exists():
                self.analysis = "缺少逐股行情，未执行"
                self.problem(self.analysis, severe=True)
                return
            if self.collection in ("采集异常", "采集失败"):
                self.used_archive = True
            analyse(root, calendar, day, daily=True)
            if not (root / "data/a_share_analysis" / f"{day}.json").is_file():
                self.analysis = "缺少分析产物"
                self.problem(f"{day} 产业链分析产物待补采")
                return
            if self.analysis != "分析异常":
                self.analysis = "分析完成"
        except Exception as exc:
            self.analysis = "分析异常"
            if (root / "data/a_share_analysis" / f"{day}.json").is_file():
                self.used_archive = True
            self.problem(f"{day} 产业链分析异常（{type(exc).__name__}）", severe=True)

    def appendix(self, root, day):
        try:
            return blocks(
                root, day, issue="；".join(self.reasons), on_problem=self.problem
            )
        except Exception as exc:
            self.problem(f"{day} 逐股附录生成异常（{type(exc).__name__}）", severe=True)
            return blocks(root, day, issue="；".join(self.reasons), unavailable=True)
