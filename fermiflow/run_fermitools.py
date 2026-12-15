#!/usr/bin/env python3
"""Run the configured Fermitools workflow from a YAML project configuration."""

import argparse
import logging
import os
import shlex
import shutil
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

from .edit_model import apply_model_policy, default_output_path, load_model_policy
from .utils import configure_logger, require_file, render_path, run_with_error_logging


logger = logging.getLogger("FermiAnalysis")


# 将 MeV 数值转换成产品文件名使用的能量标签。
# Format MeV values for product filenames.
def energy_label(energy_mev):
    if energy_mev >= 1000 and energy_mev % 1000 == 0:
        return f"{energy_mev / 1000:g}GeV"
    return f"{energy_mev:g}MeV"


# 从 YAML 读取分析设置，允许调用方覆盖能量边界。
# Load analysis settings with optional energy overrides.
def load_project(config_file, emin_override=None, emax_override=None):
    config_file = require_file(config_file, "YAML configuration")
    with config_file.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle)

    analysis = config["analysis"]
    paths = config["paths"]
    files = config["files"]
    summary = config.get("pyLikelihood", config.get("summary", {}))
    target = analysis["target"]
    emin = float(emin_override if emin_override is not None else analysis["emin"])
    emax = float(emax_override if emax_override is not None else analysis["emax"])
    if emin <= 0 or emax <= emin:
        raise ValueError("Require 0 < emin < emax.")
    mapsize_deg = float(analysis["mapsize_deg"])
    binsz = float(analysis["binsz"])
    if mapsize_deg <= 0 or binsz <= 0:
        raise ValueError("Require mapsize_deg > 0 and binsz > 0.")

    # 先生成能量和目标标签，再展开依赖它们的路径。
    # Build target and energy labels before expanding dependent paths.
    context = {
        "target": target,
        "emin": emin,
        "emax": emax,
        "energy_label": energy_label(emin),
        "energy_range": f"{energy_label(emin)}-{energy_label(emax)}",
    }
    context["analysis_name"] = f"{target}_{context['energy_label']}"
    products_dir = render_path(paths["products_dir"], context)
    context["products_dir"] = str(products_dir)
    archive_dir = render_path(
        paths.get(
            "archive_dir",
            paths.get("common_data_dir", paths.get("template_dir", "~/data/fermi")),
        ),
        context,
    )
    shared_dir = render_path(
        paths.get("shared_dir", paths.get("project_data_dir", "../shared")), context
    )
    context["archive_dir"] = str(archive_dir)
    context["common_data_dir"] = str(archive_dir)  # Legacy path placeholder.
    context["shared_dir"] = str(shared_dir)
    context["project_data_dir"] = str(shared_dir)  # Legacy path placeholder.

    # 汇总各运行模式共用的观测参数和文件位置。
    # Collect observation parameters and paths shared across modes.
    project = {
        "config_file": config_file,
        "target": target,
        "ra": float(analysis["ra"]),
        "dec": float(analysis["dec"]),
        "roi_radius": float(analysis["roi_radius"]),
        "emin": emin,
        "emax": emax,
        "mapsize_deg": mapsize_deg,
        "binsz": binsz,
        "zmax": int(analysis.get("zmax", 90)),
        "evclass": int(analysis.get("evclass", 128)),
        "evtype": int(analysis.get("evtype", 3)),
        "irfs": analysis.get("irfs", "P8R3_SOURCE_V3"),
        "analysis_name": context["analysis_name"],
        "energy_label": context["energy_label"],
        "archive_dir": archive_dir,
        "shared_dir": shared_dir,
        "rawdata_dir": render_path(paths["rawdata_dir"], context),
        "products_dir": products_dir,
        "log_dir": render_path(paths.get("log_dir", "../logs"), context),
        "ltcube": (
            render_path(files["ltcube"], context)
            if files.get("ltcube") is not None
            else None
        ),
        "catalog": files["catalog"],
        "galactic": files["galactic"],
        "isotropic": files["isotropic"],
        "base_gti": (
            render_path(files["base_gti"], context)
            if files.get("base_gti") is not None
            else None
        ),
        "sed_model": (
            render_path(files["sed_model"], context)
            if files.get("sed_model") is not None
            else None
        ),
        # One or more sources for which the post-fit summary is printed.
        # Omit this YAML section to retain the historical target-only output.
        "summary_sources": summary.get("sources", [target]),
    }

    if isinstance(project["summary_sources"], str):
        project["summary_sources"] = [project["summary_sources"]]
    elif project["summary_sources"] is None:
        project["summary_sources"] = []

    return project


# 有策略时生成编辑后的 XML，否则沿用输入文件。
# Use the original XML unless a policy requests an edited copy.
def edited_model(project, input_model, model_policy):
    """Create and return a policy-edited XML when a policy was supplied."""
    input_model = require_file(input_model, "Input model")
    if not model_policy:
        return input_model

    policy = dict(model_policy)
    output_model = default_output_path(input_model)
    _, original_free_parameters, free_parameters = apply_model_policy(
        input_model, output_model, policy
    )
    logger.info("Model policy applied: %s -> %s", input_model, output_model)
    logger.info(
        "Free parameters in edited model: %d -> %d",
        original_free_parameters,
        free_parameters,
    )
    return output_model


# 将项目设置和本次拟合的能量范围传给 FermiTarget。
# Pass project settings and the active energy interval to FermiTarget.
def make_target(
    project,
    name,
    output_dir,
    eminBin=None,
    emaxBin=None,
    input_model=None,
    require_ltcube=False,
):
    from .fermi_target import FermiTarget

    path_ltcube = project["ltcube"]
    if path_ltcube is not None and require_ltcube:
        path_ltcube = require_file(path_ltcube, "Livetime cube")

    target = FermiTarget(
        name=name,
        c_ra=project["ra"],
        c_dec=project["dec"],
        rad=project["roi_radius"],
        emin=project["emin"] if eminBin is None else eminBin,
        emax=project["emax"] if emaxBin is None else emaxBin,
        zmax=project["zmax"],
        evclass=project["evclass"],
        evtype=project["evtype"],
        mapsize_deg=project["mapsize_deg"],
        binsz=project["binsz"],
        dir_template=str(project["archive_dir"]),
        dir_rawdata=str(project["rawdata_dir"]),
        dir_products=str(output_dir),
        file_catalog=project["catalog"],
        file_diffuse=project["galactic"],
        file_pointsrc=project["isotropic"],
        irfs=project["irfs"],
        path_ltcube=str(path_ltcube) if path_ltcube is not None else None,
        path_model_input=str(input_model) if input_model else None,
    )
    return target


# 核对全能段分析依赖的已有产品。
# Check prerequisite full-band products.
def require_full_band_products(project):
    products = project["products_dir"]
    name = project["analysis_name"]
    require_file(products / f"{name}_ccube.fits", "Full-band CCUBE")
    require_file(products / f"{name}_bexpmap.fits", "Full-band exposure map")


# 按数据依赖顺序生成筛选事件和分箱产品。
# Prepare selected events and binned products in dependency order.
def run_prepare(project):
    target = make_target(project, project["analysis_name"], project["products_dir"])

    target.exam_rawdata()
    target.export_evtlist()
    target.run_gtselect()
    target.run_gtmktime()

    # check if the livetime cube already exists
    # 已有活时立方体可直接复用。
    # Reuse an existing livetime cube.
    if os.path.isfile(target.path_ltcube):
        logger.info(f"Reusing configured livetime cube: {target.path_ltcube}")
    else:
        logger.info("Generating livetime cube: %s", target.path_ltcube)
        target.run_gtltcube()

    target.run_gtbin_cmap()
    target.run_gtbin_ccube()
    target.run_gtexpcube2()
    shared_dir = project["shared_dir"]
    shared_dir.mkdir(parents=True, exist_ok=True)
    target.path_model_input = str(shared_dir / f"{project['target']}_model_16yr.xml")
    target.run_make4FGLxml()

    return target


# 准备全能段输入模型并启动似然拟合。
# Prepare the full-band model and run the likelihood fit.
def run_like(project, input_model, model_policy=None):
    require_full_band_products(project)
    input_model = edited_model(project, input_model, model_policy)
    target = make_target(
        project,
        project["analysis_name"],
        project["products_dir"],
        input_model=input_model,
        require_ltcube=True,
    )
    return target.run_gtsrcmap_gtlike2(
        str(input_model),
        summary_sources=project["summary_sources"],
    )


# 初次分箱拟合从全能段 GTI 和指定谱模型开始。
# Start each initial bin from the full-band GTI and configured spectrum.
def run_sed_bin(project, nbins, bin_index, model_policy=None):
    if nbins < 1 or not 0 <= bin_index < nbins:
        raise ValueError(f"--ibin must be between 0 and {nbins - 1}.")

    require_file(project["ltcube"], "Livetime cube")
    base_gti = require_file(project["base_gti"], "Full-band GTI")
    base_model = require_file(project["sed_model"], "SED base model")
    number = bin_index + 1
    outdir, emin, emax = sed_bin_output_dir(project, nbins, bin_index)
    if outdir.exists():
        logger.warning(
            "SED output directory already exists; reusing it and overwriting "
            "same-named products (clobber=yes): %s",
            outdir,
        )
    else:
        outdir.mkdir(parents=True)

    # 复制模型后再应用策略，避免改动全能段文件。
    # Apply edits to a bin-specific copy of the broadband model.
    input_model = outdir / f"{project['target']}_sed_{nbins}bin{number:02d}_input.xml"
    shutil.copy2(base_model, input_model)
    input_model = edited_model(project, input_model, model_policy)
    target = make_target(
        project,
        f"{project['target']}_{nbins}bin{number:02d}",
        outdir,
        emin,
        emax,
        input_model,
    )
    target.path_gti = str(base_gti)
    target.run_gtselect(startfrom="gti")
    target.path_gti = target.path_filtered
    target.run_gtbin_ccube()
    target.run_gtexpcube2(cmap=target.path_ccube)
    return target.run_gtsrcmap_gtlike2(
        str(input_model),
        summary_sources=project["summary_sources"],
    )


# 在 MeV 下对数分箱，目录名用 GeV 表示，计算保留原精度。
# Use full-precision MeV edges and rounded GeV labels for directories.
def sed_bin_output_dir(project, nbins, bin_index):
    edges = np.geomspace(project["emin"], project["emax"], nbins + 1)
    emin, emax = float(edges[bin_index]), float(edges[bin_index + 1])
    tag = f"bin_{bin_index + 1:02d}_{emin * 1e-3:.2f}-{emax * 1e-3:.2f}GeV".replace(
        ".", "p"
    )
    return (project["products_dir"] / tag).resolve(), emin, emax


# 重拟合复用已有分箱产品，只更换本次输入模型。
# Reuse bin products with the supplied refit model.
def run_sed_bin_fit(project, nbins, bin_index, input_model, model_policy=None):
    """Refit an existing SED bin without repeating event selection."""
    if nbins < 1 or not 0 <= bin_index < nbins:
        raise ValueError(f"--ibin must be between 0 and {nbins - 1}.")

    input_model = edited_model(project, input_model, model_policy)
    require_file(project["ltcube"], "Livetime cube")
    outdir, emin, emax = sed_bin_output_dir(project, nbins, bin_index)
    if not outdir.is_dir():
        raise FileNotFoundError(
            f"SED bin products not found: {outdir}. "
            "Run bin mode once without --input-model first."
        )

    logger.warning(
        "Reusing SED bin directory; same-named source maps and gtlike products "
        "will be overwritten (clobber=yes): %s",
        outdir,
    )

    target_name = f"{project['target']}_{nbins}bin{bin_index + 1:02d}"
    require_file(outdir / f"{target_name}_ccube.fits", f"{nbins}-bin SED CCUBE")
    require_file(
        outdir / f"{target_name}_bexpmap.fits", f"{nbins}-bin SED exposure map"
    )

    target = make_target(
        project,
        target_name,
        outdir,
        emin,
        emax,
        input_model,
    )
    logger.info("Using supplied SED-bin model without copying it: %s", input_model)
    return target.run_gtsrcmap_gtlike2(
        str(input_model),
        summary_sources=project["summary_sources"],
    )


# 从视场边长和像素尺度确定 TS 图网格。
# Derive the TS grid from field size and pixel scale.
def run_tsmap(project, input_model, size, binsz, model_policy=None):
    require_full_band_products(project)
    input_model = edited_model(project, input_model, model_policy)
    if size <= 0 or binsz <= 0:
        raise ValueError("--size and --binsz must be positive.")
    target = make_target(
        project,
        project["analysis_name"],
        project["products_dir"],
        input_model=input_model,
        require_ltcube=True,
    )
    return target.run_gttsmap(
        path_model=str(input_model), xsize=size, ysize=size, binsz=binsz
    )


# 为各模式声明共用参数和专用参数。
# Declare shared and mode-specific arguments.
def parse_args():
    parser = argparse.ArgumentParser(prog="fermiflow run", description="Run a Fermitools analysis using a project YAML.")
    parser.add_argument("--config", type=Path, required=True, help="Project YAML file.")
    parser.add_argument(
        "--mode", required=True, choices=("prepare", "like", "bin", "bin-fit", "tsmap"),
        help="Prepare data products, fit a full-band model (like), prepare and fit an SED bin "
             "(bin), refit an existing bin (bin-fit), or compute a TS map (tsmap).",
    )
    parser.add_argument(
        "--input-model",
        type=Path,
        help="Input model for like/tsmap, or an updated model to refit an existing bin.",
    )
    parser.add_argument("--nbins", type=int, help="Total number of logarithmic energy bins (required for bin and bin-fit).")
    parser.add_argument(
        "--ibin",
        type=int,
        help="One-based SED bin number; required for bin and bin-fit modes.",
    )
    parser.add_argument(
        "--size", type=float, help="Square TS-map size in degrees; required for tsmap."
    )
    parser.add_argument(
        "--binsz", type=float, help="TS-map pixel size in degrees; required for tsmap."
    )
    parser.add_argument(
        "--emin", type=float, help="Temporary full-band lower-energy override in MeV."
    )
    parser.add_argument(
        "--emax", type=float, help="Temporary full-band upper-energy override in MeV."
    )
    parser.add_argument(
        "--log-name", help="Log basename; timestamp is appended automatically."
    )
    parser.add_argument(
        "--model-policy",
        type=Path,
        help="Optional standalone YAML policy used to create an edited XML before fitting.",
    )
    args = parser.parse_args()

    # 按所选模式检查输入，命令行能段编号从 1 开始。
    # Validate mode inputs and one-based bin numbers.
    if args.mode in {"like", "tsmap"} and args.input_model is None:
        parser.error("--input-model is required for like and tsmap modes.")
    if args.mode in {"bin", "bin-fit"} and (args.nbins is None or args.ibin is None):
        parser.error("--nbins and --ibin are required for bin mode.")
    if args.mode in {"bin", "bin-fit"} and args.ibin is not None:
        if args.ibin < 1 or (args.nbins is not None and args.ibin > args.nbins):
            parser.error(f"--ibin must be between 1 and {args.nbins}.")
    if args.mode == "bin-fit" and args.input_model is None:
        parser.error("--input-model is required for bin-fit mode.")
    if args.mode == "tsmap" and (args.size is None or args.binsz is None):
        parser.error("--size and --binsz are required for tsmap mode.")
    return args


# 加载项目并为本次运行配置日志。
# Load the project and configure logging for this run.
def main(args):
    project = load_project(args.config, args.emin, args.emax)
    log_name = args.log_name or f"{args.mode}_{project['energy_label']}"
    log_file = configure_logger(logger, project["log_dir"], log_name)
    logger.info("Log file: %s", log_file)
    logger.info("Command: %s", shlex.join(sys.argv))
    logger.info("Config: %s", project["config_file"])
    logger.info("Mode: %s", args.mode)
    logger.info("Energy range: %g--%g MeV", project["emin"], project["emax"])
    logger.info(
        "pyLikelihood refit sources: %s", ", ".join(project["summary_sources"]) or "none"
    )
    if args.input_model is not None:
        logger.info("Input model: %s", args.input_model.expanduser().resolve())
    if args.model_policy is not None:
        logger.info("Model policy: %s", args.model_policy.expanduser().resolve())

    model_policy = load_model_policy(args.model_policy) if args.model_policy else None

    # 分派运行模式，进入计算函数前将能段编号转换为从 0 开始。
    # Dispatch the workflow and convert bin numbers to zero-based indices.
    if args.mode == "prepare":
        run_prepare(project)
    elif args.mode == "like":
        run_like(project, args.input_model, model_policy)
    elif args.mode == "bin":
        run_sed_bin(project, args.nbins, args.ibin - 1, model_policy)
    elif args.mode == "bin-fit":
        run_sed_bin_fit(
            project, args.nbins, args.ibin - 1, args.input_model, model_policy
        )
    elif args.mode == "tsmap":
        run_tsmap(project, args.input_model, args.size, args.binsz, model_policy)
    else:
        logger.error("Unknown mode: %s", args.mode)


if __name__ == "__main__":
    args = parse_args()
    raise SystemExit(
        run_with_error_logging(lambda: main(args), logger, args.log_name or args.mode)
    )
