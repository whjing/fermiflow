"""Generate SED jobs from the project YAML in the project scripts directory."""
import argparse
from pathlib import Path
import re
import shlex

import yaml

from .run_fermitools import load_project
from .sed_filter import filter_one_job, load_config
from .sed_submit import write_submit_script


def main():
    parser = argparse.ArgumentParser(prog="fermiflow sed-grid", description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="SED project YAML")
    parser.add_argument("--refit", action="store_true", help="Generate bin-fit jobs using filter_config or explicit refits")
    args = parser.parse_args()
    config = args.config.resolve()
    document = yaml.safe_load(config.read_text())
    grid = document.get("sed_grid", {})
    n = grid.get("nbins")
    if type(n) is not int or n < 1:
        parser.error("sed_grid.nbins must be a positive integer")
    nodes = grid.get("nodes", [])
    if not isinstance(nodes, list) or any(not re.fullmatch(r"[\w.-]+", str(node)) for node in nodes):
        parser.error("nodes must be a list of node names")
    jobs = {}
    if args.refit and ("sed_filter" in document or grid.get("filter_config")):
        if grid.get("refits"):
            parser.error("choose filter_config or refits")
        settings = load_config(config if "sed_filter" in document else config.parent / grid["filter_config"])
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
