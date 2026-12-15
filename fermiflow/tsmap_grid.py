#!/usr/bin/env python3
"""Generate fixed XML models and independent Slurm jobs for TS maps."""
import argparse
import copy
import math
import shlex
import xml.etree.ElementTree as ET
from pathlib import Path

from .spatial_grid import (
    conda_activation_lines, file_label, load_grid_config, resolve_path,
    resolve_slurm_config,
)


# 为一张 TS 图生成作业，传入模型和像素尺度。
# Write a TS-map job with its model and pixel scale.
def write_job(path, tag, project, model, size, binsz, slurm):
    quote = lambda value: shlex.quote(str(value))
    lines = [
        "#!/usr/bin/env bash", f"#SBATCH --job-name={tag}",
        "#SBATCH --nodes=1", "#SBATCH --ntasks=1", "#SBATCH --cpus-per-task=1",
        f"#SBATCH --output={slurm['log_dir']}/{tag}.log",
        f"#SBATCH --error={slurm['log_dir']}/{tag}.log",
        "#SBATCH --open-mode=truncate",
        "", "set -eo pipefail", *conda_activation_lines(slurm),
        "conda activate fermi", f"cd {quote(slurm['working_dir'])}",
        f"fermiflow run --config {quote(project)} --mode tsmap "
        f"--input-model {quote(model)} --size {size:g} --binsz {binsz:g} "
        f'--log-name "{tag}_${{SLURM_JOB_ID:-local}}"',
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    path.chmod(0o750)


# 读取模型和任务配置，区分命令行与 YAML 的路径基准。
# Resolve CLI paths from the caller and YAML paths from the config.
def generate_grid(config_path, input_model):
    config_path = config_path.expanduser().resolve()
    base = config_path.parent
    config = load_grid_config(config_path)
    # CLI input is relative to the caller; YAML paths are relative to YAML.
    input_model = input_model.expanduser().resolve()
    project = resolve_path(config["project_config"], base)
    if not project.is_file():
        raise FileNotFoundError(project)
    tree = ET.parse(input_model)
    available = {source.get("name") for source in tree.getroot().findall("source")}
    output = resolve_path(config.get("output_dir"), base) or input_model.parent
    tasks = config.get("tasks", [])
    defaults = config.get("defaults") or {}
    delay = float(config.get("submit_delay_seconds", 300))
    if not math.isfinite(delay) or delay < 0 or not tasks:
        raise ValueError("Provide tasks and a finite, nonnegative submit delay.")
    planned, tags = [], set()
    # 先核对待删除源是否存在，跳过无法生成的组合。
    # Skip removal requests whose sources are missing.
    for task in tasks:
        removed = task.get("remove_sources", [])
        if not isinstance(removed, list) or any(not isinstance(name, str) for name in removed):
            raise ValueError("remove_sources must be a list of exact XML source names.")
        removed = list(dict.fromkeys(removed))
        missing = set(removed) - available
        if missing:
            print(f"Skip task remove_sources={removed}: sources not found in input XML: "
                  f"{', '.join(sorted(missing))}")
            continue
        tag = "tsmap-" + ("-".join(file_label(name) for name in removed) if removed else "res")
        if tag in tags:
            raise ValueError(f"Duplicate output tag: {tag}")
        tags.add(tag)
        size = float(task.get("size", defaults.get("size", 2)))
        binsz = float(task.get("binsz", defaults.get("binsz", .01)))
        if not all(math.isfinite(value) and value > 0 for value in (size, binsz)) or size < binsz:
            raise ValueError(f"Invalid size or binsz for {tag}")
        planned.append((tag, removed, size, binsz))
    slurm_config = dict(config.get("slurm") or {})
    # Keep task scripts and logs beside this input's outputs unless overridden.
    if not slurm_config.get("sbatch_dir"):
        slurm_config["sbatch_dir"] = str(output / "sbatch")
    if not slurm_config.get("log_dir"):
        slurm_config["log_dir"] = str(output / "logs")
    slurm = resolve_slurm_config(slurm_config, base, base.parent, "tsmap_grid")
    output.mkdir(parents=True, exist_ok=True)
    jobs = []
    # 按任务生成独立 XML，避免不同删除组合相互影响。
    # Write independent XML models for each removal set.
    for tag, removed, size, binsz in planned:
        model = output / f"{tag}.xml"
        if model == input_model:
            raise ValueError("Output XML would overwrite the input template; choose another output_dir.")
        root = copy.deepcopy(tree.getroot())
        for source in list(root.findall("source")):
            if source.get("name") in removed:
                root.remove(source)
        for parameter in root.iter("parameter"):
            parameter.set("free", "0")
        ET.indent(root, space="  ")
        ET.ElementTree(root).write(model, encoding="UTF-8", xml_declaration=True)
        job = slurm["sbatch_dir"] / f"{tag}.sbatch"
        write_job(job, tag, project, model, size, binsz, slurm)
        jobs.append(job)
        print(f"{tag}: remove={removed}; size={size:g}; binsz={binsz:g}; map={model.with_suffix('.fits')}")
    submit = slurm["sbatch_dir"] / "submit_tsmap.sh"
    lines = ["#!/usr/bin/env bash", "set -euo pipefail", "",
             "# Review the .sbatch files before running this script."]
    # 只在相邻提交之间等待。
    # Delay only between submissions.
    for index, job in enumerate(jobs):
        if index:
            lines.append(f"sleep {delay:g}")
        lines.append(f"sbatch {shlex.quote(str(job))}")
    submit.write_text("\n".join(lines) + "\n", encoding="utf-8")
    submit.chmod(0o750)
    print(f"Generated {len(jobs)} jobs; submit manually: bash {submit}")


# 解析输入模型和配置路径。
# Parse input model and configuration paths.
def main():
    parser = argparse.ArgumentParser(prog="fermiflow tsmap-grid", description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="TS-map grid YAML with source-removal tasks and map settings.")
    parser.add_argument("--input-model", required=True, type=Path, help="Fitted source-model XML to use as the template for all tasks.")
    args = parser.parse_args()
    generate_grid(args.config, args.input_model)


if __name__ == "__main__":
    main()
