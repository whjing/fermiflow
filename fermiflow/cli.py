"""Command-line entry point for fermiflow."""

from __future__ import annotations

import argparse
import json
import re
from importlib import metadata
import subprocess
import sys
from pathlib import Path

# 优先读安装来源中的提交号，缺失时再查构建记录。
# Prefer the installation commit, falling back to the build stamp.
def version_text() -> str:
    """Report the installed package version and its source commit."""
    try:
        package = metadata.distribution("fermiflow")
    except metadata.PackageNotFoundError:
        return "fermiflow (not installed)"

    origin = json.loads(package.read_text("direct_url.json") or "{}")
    commit = origin.get("vcs_info", {}).get("commit_id") #获取git提交号
    if not commit:
        commit_file = package.locate_file("fermiflow/_git_commit.txt")
        if commit_file.is_file():
            commit = commit_file.read_text(encoding="utf-8").strip()
    return f"fermiflow {package.version} (git: {commit or 'unknown'})"


# 区分初始化模板和可执行命令，二者分别注册。
# Register templates separately from executable workflows.
INIT_TEMPLATES = {
    "project": "fermitools_project.yaml",
    "spatial": "spatial_fit.yaml",
    "spatial-grid": "spatial_grid.yaml",
    "tsmap-grid": "tsmap_grid.yaml",
    "spectral-grid": "spectral_grid.yaml",
    "model-policy": "model_policy.yaml",
    "sed-grid": "sed_grid.yaml",
}

WORKFLOWS = {
    "run": ("run_fermitools.py", "Prepare data, fit models, fit SED bins, or make TS maps."),
    "spatial": ("fit_spatial.py", "Fit source positions and extensions with Fermipy."),
    "spatial-grid": ("spatial_grid.py", "Generate, plot, and compare spatial models."),
    "tsmap-grid": ("tsmap_grid.py", "Generate TS-map models and Slurm job scripts."),
    "spectral-grid": ("spectral_grid.py", "Generate and compare PL/LP spectral combinations."),
    "download": ("download.sh", "Download URLs in parallel with wget."),
    "model": ("edit_model.py", "Set free and fixed parameters in a model XML."),
    "sed-grid": ("sed_grid.py", "Generate initial or refit SED-bin Slurm jobs."),
}


PACKAGE_DIR = Path(__file__).resolve().parent


# Shell 脚本交给 Bash，Python 模块用当前解释器运行以支持相对导入。
# Use Bash for shell scripts and Python's module mode for package imports.
def run_script(script_name: str, script_args: list[str]) -> int:
    script = PACKAGE_DIR / script_name
    if not script.is_file():
        raise SystemExit(
            f"Cannot find {script}. Reinstall or repair this checkout."
        )

    if script_args[:1] == ["--"]:
        script_args = script_args[1:]

    command = ["bash", str(script)] if script.suffix == ".sh" else [sys.executable, "-m", f"fermiflow.{script.stem}"]
    return subprocess.run([*command, *script_args], check=False).returncode


# 从安装包或源码目录复制模板，保留已有配置。
# Copy a packaged or local template without overwriting user files.
def write_template(path: Path, template_name: str, replacements=None) -> None:
    """Copy one bundled generic YAML template without overwriting a file."""
    if path.exists():
        raise SystemExit(f"Refusing to overwrite existing file: {path}")

    template = PACKAGE_DIR / "configs" / template_name
    if not template.is_file():
        template = PACKAGE_DIR.parent / "configs" / template_name
    if not template.is_file():
        raise SystemExit(f"Bundled template not found: {template_name}")
    text = template.read_text(encoding="utf-8")
    for key, value in (replacements or {}).items():
        text = text.replace(f"__{key.upper()}__", str(value))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"Created template: {path}")


# 将能量标签换算成 MeV，供空间分析模板使用。
# Convert the energy label to MeV for spatial templates.
def spatial_replacements(target: str, energy_label: str):
    energy = re.fullmatch(r"(\d+(?:\.\d+)?)(MeV|GeV)", energy_label, re.IGNORECASE)
    # A custom filename label carries no numerical selection information.
    emin = float(energy[1]) * (1000 if energy[2].lower() == "gev" else 1) if energy else 1000
    return {
        "emin_mev": emin,
        "target": target,
        "energy_label": energy_label,
        "analysis_name": f"{target}_{energy_label}",
    }


# 顶层只处理公共选项，其余参数交给子命令。
# Parse common options here and forward workflow arguments.
def main() -> None:
    parser = argparse.ArgumentParser(
        prog="fermiflow",
        description="Run scripts from the currently installed fermiflow checkout.",
        epilog="Use fermiflow COMMAND -h for the options of a specific command.",
    )
    parser.add_argument("--version", action="version", version=version_text())

    subparsers = parser.add_subparsers(dest="command", required=True)
    init = subparsers.add_parser("init", help="Generate a YAML configuration template.")
    init.add_argument("--mode", required=True, choices=INIT_TEMPLATES, help="Type of YAML template to create.")
    init.add_argument("--config", type=Path, help="Output YAML path (defaults to the template filename).")
    init.add_argument("--target", help="Target name for spatial, tsmap-grid and sed-grid templates (default: myTarget).")
    init.add_argument("--energy-label", help="Energy label for spatial templates (default: 2GeV).")
    # Workflow-specific options are deliberately not duplicated here.  They
    # are collected below and passed straight to their implementing script.
    for name, (_, description) in WORKFLOWS.items():
        subparsers.add_parser(name, help=description, add_help=False)

    # Forward unknown options to the selected workflow.  This lets users write
    # ``fermiflow spatial --config ...`` as well as the older ``-- --config``
    # form, without teaching this lightweight wrapper every workflow option.
    args, forwarded_args = parser.parse_known_args()
    # 初始化只写 YAML，不启动分析。
    # Initialization writes YAML without starting an analysis.
    if args.command == "init":
        if forwarded_args:
            init.error("unrecognized arguments: " + " ".join(forwarded_args))

        template = INIT_TEMPLATES[args.mode]
        replacements = None
        if args.mode in {"spatial", "spatial-grid", "tsmap-grid"}:
            replacements = spatial_replacements(
                args.target or "myTarget", args.energy_label or "2GeV"
            )
        elif args.mode == "sed-grid":
            if args.energy_label is not None:
                init.error("Set analysis.emin and analysis.emax in the SED YAML instead of --energy-label")
            replacements = {"target": args.target or "myTarget"}
        elif args.target is not None or args.energy_label is not None:
            init.error("--target and --energy-label are not supported for this template")

        output = args.config or Path(template)
        write_template(output.expanduser().resolve(), template, replacements)
        return

    script_name, _ = WORKFLOWS[args.command]
    raise SystemExit(run_script(script_name, forwarded_args))


if __name__ == "__main__":
    main()
