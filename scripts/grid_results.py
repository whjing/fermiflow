"""Likelihood checkpoints and rankings shared by the two grid comparisons."""
import math
import re
from pathlib import Path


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
    if "Traceback (most recent call last)" in text or "Workflow stopped" in text:
        raise ValueError("workflow failed")
    if "Model fitting workflow completed." not in summary:
        raise ValueError("workflow completion missing")
    values = re.findall(r"-log\(Likelihood\):\s*(\S+)", cli)
    nll = float(values[-1]) if values else math.nan
    if not math.isfinite(nll):
        raise ValueError("command-line MINUIT likelihood missing or nonfinite")
    recorded = summary.partition("\n")[0].strip().removeprefix(":").strip()
    if recorded and Path(recorded).name != model.name:
        raise ValueError(f"MINUIT XML mismatch: logged {recorded}, expected {model}")
    if not model.is_file():
        raise ValueError(f"MINUIT XML missing: {model}")

    # MIGRAD can report a bad matrix that the final HESSE subsequently recovers.
    hesse = re.findall(r"FROM HESSE\s+STATUS=([^\n]+?)\s+\d+ CALLS\b", cli)
    return nll, hesse[-1].strip() if hesse else "unknown", text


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


def print_model_ranks(rows, nll_key, *, spatial=False):
    width = max(len(row["tag"]) for row in rows) + 2
    print(f"{'rank_likelihood':>15}  {'rank_AIC':>8}  {'model':<{width}}{'-logL':>13}  "
          f"{'ΔTS vs ref':>10}  {'k':>3}  {'Δk':>3}  {'ΔAIC':>8}  {'HESSE':<10}"
          + ("  spatial fits" if spatial else ""))
    for row in rows:
        print(f"{row['rank_likelihood']:15}  {row['rank_AIC']:8}  {row['tag']:<{width}}{row[nll_key]:13.2f}  "
              f"{row['delta_ts']:10.2f}  {row['k']:3}  {row['delta_k']:3}  {row['delta_aic']:8.2f}  "
              f"{row['minuit_hesse']:<10}" + (f"  {row['spatial_fits']}" if spatial else ""))
