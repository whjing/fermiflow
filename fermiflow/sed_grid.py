"""Generate SED jobs from the project YAML in the project scripts directory."""
import argparse
import math
import xml.etree.ElementTree as ET
from pathlib import Path
import re
import shlex
import stat

import yaml

from .run_fermitools import load_project
from .edit_model import NORMALIZATION_NAMES, count_free_parameters, read_ts_values

SUBMIT_DELAY_SECONDS = 3


# 以筛选配置所在目录为准查找每个能段的文件。
# Resolve each bin's files relative to its filter configuration.
def resolve_path(value, base_dir):
    """Resolve one YAML path relative to the YAML file itself."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base_dir / path).resolve()


# 旧筛选模式优先找已知归一化名称，找不到时回退至首个参数。
# Legacy filtering falls back to the first parameter if no known norm is found.
def normalization_parameter(source):
    """Return the source spectrum's normalization parameter, if any."""
    spectrum = source.find("spectrum")
    if spectrum is None:
        return None
    parameters = spectrum.findall("parameter")
    for parameter in parameters:
        if parameter.get("name", "").lower() in NORMALIZATION_NAMES:
            return parameter
    return parameters[0] if parameters else None


# 固定弱源参数，可保留归一化原有状态。
# Freeze a weak source while optionally preserving its norm flag.
def fix_low_ts_source(source, keep_normalization):
    """Fix all source parameters, optionally preserving norm's free state."""
    norm = normalization_parameter(source) if keep_normalization else None
    changed = 0
    for parameter in source.iter("parameter"):
        if parameter is norm:
            continue
        if parameter.get("free") != "0":
            parameter.set("free", "0")
            changed += 1
    return changed


# 将阈值写入文件名并保留后续工具要求的后缀。
# Encode the threshold while keeping the required XML suffix.
def output_model_path(input_model, threshold):
    """Return a downstream-compatible ``*-tsltX_input.xml`` name."""
    suffix = f"-tslt{threshold:g}_input.xml"
    if input_model.name.endswith("_input.xml"):
        return input_model.with_name(input_model.name.removesuffix("_input.xml") + suffix)
    return input_model.with_name(input_model.stem + suffix)


# 每次只处理一对明确指定的输入模型和 TS 结果。
# Process one explicit model and TS result pair.
def filter_one_job(job, threshold, keep_normalization_sources, *, refit_norms=None):
    """Make one filtered XML from one explicitly supplied XML/results pair."""
    input_model = job["input_model"]
    results_file = job["results_file"]
    output_model = job.get("output_model") or output_model_path(input_model, threshold)

    if not input_model.is_file():
        raise FileNotFoundError(f"Input XML not found: {input_model}")
    if not results_file.is_file():
        raise FileNotFoundError(f"Results file not found: {results_file}")

    ts_values = read_ts_values(results_file)
    if not ts_values:
        raise ValueError(f"No source TS values found in: {results_file}")

    tree = ET.parse(input_model)
    root = tree.getroot()
    original_free = count_free_parameters(root)
    fixed_sources = []
    untouched_sources = []

    # 两种筛选模式对阈值边界和缺失 TS 的处理不同。
    # The two modes differ at the threshold and for missing TS.
    for source in root.findall("source"):
        name = source.get("name", "")
        ts = ts_values.get(name)
        # 重拟合只放开目标、背景或 TS 严格大于阈值的源的归一化。
        # Refits free only the norms of protected sources, backgrounds and sources above threshold.
        if refit_norms is not None:
            selected = name in refit_norms or (ts is not None and math.isfinite(ts) and ts > threshold)
            spectrum = source.find("spectrum")
            norm = None
            if selected and spectrum is not None:
                norm = next((p for p in spectrum.findall("parameter")
                             if p.get("name") == spectrum.get("normPar")), None)
                if norm is None:
                    norm = next((p for p in spectrum.findall("parameter")
                                 if p.get("name", "").lower() in NORMALIZATION_NAMES), None)
            if selected and norm is None:
                raise ValueError(f"Cannot identify spectral normalization for {name}")
            for parameter in source.iter("parameter"):
                parameter.set("free", "1" if parameter is norm else "0")
            continue
        # 仅筛选时，TS 缺失或达到阈值的源保持原状。
        # Filter-only mode preserves sources with missing TS or TS at or above threshold.
        if ts is None or ts >= threshold:
            untouched_sources.append((name, ts))
            continue

        keep_norm = name in keep_normalization_sources
        changed = fix_low_ts_source(source, keep_norm)
        fixed_sources.append((name, ts, changed, keep_norm))

    output_model.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(tree, space="  ")
    tree.write(output_model, encoding="UTF-8", xml_declaration=True)
    return {
        "ibin": job["ibin"],
        "input_model": input_model,
        "results_file": results_file,
        "output_model": output_model,
        "original_free": original_free,
        "final_free": count_free_parameters(root),
        "fixed_sources": fixed_sources,
        "untouched_sources": untouched_sources,
    }


# 兼容项目内嵌的筛选段和独立配置。
# Accept embedded filtering settings or a separate file.
def load_filter_config(config_file):
    config_file = Path(config_file).expanduser().resolve()
    with config_file.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    if "sed_filter" in config and "analysis" in config:
        config = dict(config["sed_filter"], project_config=str(config_file))
    else:
        config = config.get("sed_filter", config)
    base_dir = config_file.parent

    required = ("project_config", "nbins", "jobs")
    missing = [key for key in required if key not in config]
    if missing:
        raise ValueError("Missing sed_filter setting(s): " + ", ".join(missing))

    if not config["jobs"]:
        raise ValueError("jobs must contain at least one manually paired XML/results entry.")

    jobs = []
    for item in config["jobs"]:
        if not {"ibin", "input_model", "results_file"} <= set(item):
            raise ValueError("Each jobs entry needs ibin, input_model, and results_file.")
        job = dict(item)
        job["ibin"] = int(job["ibin"])
        job["input_model"] = resolve_path(job["input_model"], base_dir)
        job["results_file"] = resolve_path(job["results_file"], base_dir)
        if job.get("output_model"):
            job["output_model"] = resolve_path(job["output_model"], base_dir)
        jobs.append(job)

    ibins = [job["ibin"] for job in jobs]
    # 防止能段编号重复或越界。
    # Reject duplicate and out-of-range bins.
    if len(ibins) != len(set(ibins)):
        raise ValueError("Each SED bin may appear only once in jobs.")
    if any(ibin < 1 or ibin > int(config["nbins"]) for ibin in ibins):
        raise ValueError("Every ibin must be between 1 and nbins.")

    return {
        "config_file": config_file,
        "project_config": resolve_path(config["project_config"], base_dir),
        "nbins": int(config["nbins"]),
        "threshold": float(config.get("ts_threshold", 2.0)),
        "keep_normalization_sources": set(config.get("keep_normalization_sources", [])),
        "jobs": sorted(jobs, key=lambda job: job["ibin"]),
    }


# 汇总提交命令，相邻作业间隔三秒。
# Separate consecutive job submissions by three seconds.
def write_submit_script(sbatch_files, sbatch_dir, filename):
    """Write a master submission script with a fixed gap between jobs."""
    submit_script = sbatch_dir / filename
    commands = f"\nsleep {SUBMIT_DELAY_SECONDS}\n".join(
        f"sbatch {shlex.quote(str(sbatch_file))}" for sbatch_file in sbatch_files
    )
    submit_script.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n\n"
        "# Review the .sbatch files before running this script.\n"
        f"{commands}\n",
        encoding="utf-8",
    )
    submit_script.chmod(submit_script.stat().st_mode | stat.S_IXUSR)
    return submit_script


# 选择初次拟合、只生成 XML 或重拟合。
# Choose initial fitting, XML filtering alone or refitting.
def main():
    parser = argparse.ArgumentParser(prog="fermiflow sed-grid", description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="SED project YAML")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--filter-only", action="store_true", help="Create filtered XML only, preserving the original low-TS policy")
    mode.add_argument("--refit", action="store_true", help="Generate bin-fit jobs using sed_filter, filter_config or explicit refits")
    args = parser.parse_args()
    config = args.config.resolve()
    # 只筛选时写出 XML 后返回，不创建 Slurm 作业。
    # Stop after XML generation in filter-only mode.
    if args.filter_only:
        settings = load_filter_config(config)
        for job in settings["jobs"]:
            result = filter_one_job(job, settings["threshold"], settings["keep_normalization_sources"])
            print(f"Bin {job['ibin']}: {result['output_model']} "
                  f"(free: {result['original_free']} -> {result['final_free']})")
        return

    document = yaml.safe_load(config.read_text())
    grid = document.get("sed_grid", {})
    n = grid.get("nbins")
    if type(n) is not int or n < 1:
        parser.error("sed_grid.nbins must be a positive integer")
    nodes = grid.get("nodes", [])
    if not isinstance(nodes, list) or any(not re.fullmatch(r"[\w.-]+", str(node)) for node in nodes):
        parser.error("nodes must be a list of node names")
    jobs = {}
    # 自动重拟合先核对分箱数量和全部配对文件。
    # Check the bin count and all input pairs before filtered refits.
    if args.refit and ("sed_filter" in document or grid.get("filter_config")):
        if grid.get("refits"):
            parser.error("choose filter_config or refits")
        settings = load_filter_config(config if "sed_filter" in document else config.parent / grid["filter_config"])
        if settings["project_config"] != config or settings["nbins"] != n:
            parser.error("filter_config must reference this project and use the same nbins")
        for job in settings["jobs"]:
            for key in ("input_model", "results_file"):
                if not job[key].is_file():
                    parser.error(f"bin {job['ibin']}: missing {key}: {job[key]}")
        backgrounds = grid.get("background_norms")
        if backgrounds is None:
            backgrounds = [Path(document["files"][key]).stem for key in ("galactic", "isotropic")]
        if not isinstance(backgrounds, list):
            parser.error("sed_grid.background_norms must be a list of XML source names")
        always_free = settings["keep_normalization_sources"].union(backgrounds)
        for job in settings["jobs"]:
            result = filter_one_job(job, settings["threshold"], settings["keep_normalization_sources"],
                                    refit_norms=always_free)
            jobs[job["ibin"]] = result["output_model"]
            print(f"Bin {job['ibin']}: {job['input_model']} + {job['results_file']} -> "
                  f"{result['output_model']} (free: {result['original_free']} -> {result['final_free']})")
    # 如果已手动准备模型，直接使用指定的重拟合 XML。
    # Use supplied XML models for manual refits.
    elif args.refit:
        for item in grid.get("refits") or []:
            i = item["ibin"]
            if type(i) is not int or not 1 <= i <= n or i in jobs:
                parser.error(f"invalid or duplicate refit bin: {i}")
            model = (config.parent / Path(item["input_model"]).expanduser()).resolve()
            if not model.is_file():
                parser.error(f"missing refit XML: {model}")
            jobs[i] = model
        if not jobs:
            parser.error("add ibin and input_model entries to sed_grid.refits")
    else:
        jobs = dict.fromkeys(range(1, n + 1))
    stage = "refit" if args.refit else "initial"
    root = load_project(config)["products_dir"].resolve()
    scripts = root / "sbatch" / stage
    logs = root / "logs" / stage
    scripts.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    files = []
    # 每个能段写一个作业，初拟合走 bin，重拟合走 bin-fit。
    # Use bin for initial fits and bin-fit for refits, one job per bin.
    for i, model in jobs.items():
        tag = f"sed-{n}bin-{stage}-{i:02d}"
        command = ["fermiflow", "run", "--config", str(config), "--mode", "bin-fit" if model else "bin",
                   "--nbins", str(n), "--ibin", str(i), "--log-name", tag]
        if model:
            command.extend(["--input-model", str(model)])
        lines = ["#!/usr/bin/env bash", f"#SBATCH --job-name={tag}", "#SBATCH --nodes=1",
                 "#SBATCH --ntasks=1", "#SBATCH --cpus-per-task=1",
                 f'#SBATCH --output="{logs}/%x-%j.log"', "#SBATCH --open-mode=truncate"]
        if nodes:
            lines.append(f"#SBATCH --nodelist={nodes[(i - 1) % len(nodes)]}")
        conda_sh = Path(grid.get("conda_sh", "~/miniforge3/etc/profile.d/conda.sh")).expanduser()
        lines.extend(["", "set -eo pipefail", f"source {shlex.quote(str(conda_sh))}", "conda activate fermi",
                      f"cd {shlex.quote(str(Path.cwd()))}", "exec " + shlex.join(command)])
        path = scripts / f"{tag}.sbatch"
        path.write_text("\n".join(lines) + "\n")
        files.append(path)
    master = write_submit_script(files, scripts.parent, f"submit_{stage}.sh")
    print(f"Generated {len(files)} jobs. Submit with: bash {shlex.quote(str(master))}")


if __name__ == "__main__":
    main()
