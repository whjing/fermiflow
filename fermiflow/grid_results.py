"""Likelihood checkpoints and rankings shared by the two grid comparisons."""
import math
import re
from pathlib import Path


# 只取最近一次运行的命令行 MINUIT 结果，排除 Python 重拟合。
# Isolate the last run's CLI MINUIT block before the Python refit.
def read_minuit_checkpoint(log, model):
    """Read the CLI MINUIT result. The subsequent Python fit is a separate stage."""
    text = log.read_text(encoding="utf-8", errors="replace")
    # Older stable logs can contain more than one invocation.
    text = re.split(r"(?m)^.*?\| INFO\s+\| Log file: ", text)[-1]
    stage = text.rpartition("[DONE] gtlike (DRMNFB) finished")[2]
    stage = stage.rpartition("[RUN] Starting gtlike...")[2]
    cli, done, summary = stage.partition("[DONE] gtlike (MINUIT) finished")
    if not done:
        raise ValueError("command-line MINUIT did not finish")
    optimizers = list(re.finditer(r"\bOptimizer\s*:\s*(\w+)", cli))
    if optimizers:
        optimizer = optimizers[-1]
        if optimizer[1] != "MINUIT":
            raise ValueError("MINUIT optimizer block missing")
        cli = cli[optimizer.end():]
    # 检查整次运行是否成功，避免将中断的任务计入排名。
    # Reject interrupted workflows before ranking.
    if "Traceback (most recent call last)" in text or "Workflow stopped" in text:
        raise ValueError("workflow failed")
    if "Model fitting workflow completed." not in summary:
        raise ValueError("workflow completion missing")
    values = re.findall(r"-log\(Likelihood\):\s*(\S+)", cli)
    nll = float(values[-1]) if values else math.nan
    if not math.isfinite(nll):
        raise ValueError("command-line MINUIT likelihood missing or nonfinite")
    # 对照日志和 XML 文件名，避免配错模型。
    # Match the logged filename to the expected XML.
    recorded = summary.partition("\n")[0].strip().removeprefix(":").strip()
    if recorded and Path(recorded).name != model.name:
        raise ValueError(f"MINUIT XML mismatch: logged {recorded}, expected {model}")
    if not model.is_file():
        raise ValueError(f"MINUIT XML missing: {model}")

    # MIGRAD can report a bad matrix that the final HESSE subsequently recovers.
    # 以最后一次 HESSE 状态判断误差矩阵质量。
    # Report the final HESSE status for covariance checks.
    hesse = re.findall(r"FROM HESSE\s+STATUS=([^\n]+?)\s+\d+ CALLS\b", cli)
    return nll, hesse[-1].strip() if hesse else "unknown", text


# AIC 的一半等于负对数似然加 k，乘二不影响排名。
# Rank by NLL plus k, which equals half the AIC.
def rank_models(rows, nll_key):
    """Rank by increasing NLL and AIC, sharing a rank on exact ties."""
    for field, score in (("rank_likelihood", lambda row: row[nll_key]),
                         ("rank_AIC", lambda row: row[nll_key] + row["k"])):
        previous = None
        for index, row in enumerate(sorted(rows, key=score), 1):
            current = score(row)
            if current != previous:
                rank = index
                previous = current
            row[field] = rank


# 将两个排名和拟合状态排成终端表格。
# Format both rankings and fit status for the terminal.
def print_model_ranks(rows, nll_key, *, spatial=False):
    from tabulate import tabulate

    columns = {
        "rank_likelihood": "rank_likelihood",
        "rank_AIC": "rank_AIC",
        "model": "tag",
        "-logL": nll_key,
        "ΔTS vs ref": "delta_ts",
        "k": "k",
        "Δk": "delta_k",
        "ΔAIC": "delta_aic",
        "HESSE": "minuit_hesse",
    }
    if spatial:
        columns["spatial fits"] = "spatial_fits"
    table = [[row[key] for key in columns.values()] for row in rows]
    print(tabulate(table, headers=list(columns), tablefmt="plain", floatfmt=".2f",
                   numalign="right", stralign="left", disable_numparse=[2, 8]))
