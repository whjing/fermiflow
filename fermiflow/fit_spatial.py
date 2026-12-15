#!/usr/bin/env python3
"""Run one Fermipy spatial-fit configuration.

Example:
    fermiflow spatial --config ../configs/spatial_fit.yaml
"""

import argparse
import copy
import logging
from glob import glob, has_magic
from math import isfinite
from pathlib import Path

import yaml
from .edit_model import apply_model_policy, default_output_path, load_model_policy
from .utils import configure_logger, require_file, render_path, run_with_error_logging


logger = logging.getLogger("spatial_fit")


# 读取点源定位的 68% 误差半径。
# Read the 68% localization radius for a point source.
def localization_r68(localization_result):
    """Return Fermipy's 68% localization radius in degrees, when available."""
    if not localization_result:
        return None

    value = localization_result.get("pos_r68", localization_result.get("r68"))
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if isfinite(value) and value > 0 else None


# 延展半径描述辐射分布，与中心定位误差分开处理。
# Keep source extent separate from centroid uncertainty.
def extension_r68(extension_result):
    """Read Fermipy's best-fit extension radius from ``gta.extension`` output."""
    if not extension_result:
        return None

    for key in ("ext", "extension", "SpatialWidth"):
        try:
            value = float(extension_result.get(key))
        except (AttributeError, TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


# 将拟合位置和半径写成 DS9 可叠加的区域。
# Export fitted positions and radii as DS9 overlays.
def write_ds9_regions(
    gta,
    source_configs,
    region_file,
    localization_results=None,
    extension_results=None,
):
    """Write fitted centres plus unlabelled containment circles.

    Extended sources retain their fitted r68 circle.  Point sources retain a
    dashed localisation-r68 circle.  In both cases the source name appears
    only beside the centre marker. Failed point localizations use an orange
    diamond at the returned candidate position. The fitting workflow also adopts
    valid failed-localization candidates in the ROI before writing products.
    """
    localization_results = localization_results or {}
    extension_results = extension_results or {}

    with region_file.open("w", encoding="utf-8") as handle:
        handle.write("# Region file format: DS9 version 4.1\n")
        handle.write(
            'global color=cyan width=2 font="helvetica 10 normal roman" '
            "select=1 highlite=1 dash=0 fixed=0 edit=1 move=1 "
            "delete=1 include=1 source=1\n"
        )
        handle.write("fk5\n")

        # 逐源选择标记和轮廓，区分定位状态。
        # Choose markers and outlines according to fit status.
        for source_config in source_configs:
            source_name = source_config["name"]

            if source_name not in gta.roi:
                logger.warning(
                    "Source not found while writing region, skipped: %s",
                    source_name,
                )
                continue

            source = gta.roi.get_source_by_name(source_name)
            ra = source["ra"]
            dec = source["dec"]
            spatial_model = source["SpatialModel"]
            requested_model = source_config.get("spatial_model", "PointSource")
            is_point_source = requested_model == "PointSource"

            marker = "cross"
            color = "cyan"
            if is_point_source:
                result = localization_results.get(source_name) or {}
                failed = any(
                    key in result and not bool(result[key])
                    for key in ("fit_success", "fit_inbounds")
                )
                pos_r68 = localization_r68(result)
                if failed:
                    marker, color = "diamond", "orange"
                    try:
                        candidate_ra = float(result["ra"])
                        candidate_dec = float(result["dec"])
                        valid_candidate = (
                            isfinite(candidate_ra) and isfinite(candidate_dec)
                            and -90 <= candidate_dec <= 90
                        )
                    except (KeyError, TypeError, ValueError):
                        valid_candidate = False
                    if valid_candidate:
                        ra, dec = candidate_ra % 360, candidate_dec
                        logger.warning(
                            "Failed localization for %s: region shows candidate "
                            "(%.6f, %.6f), marked with an orange diamond.",
                            source_name, ra, dec,
                        )
                    else:
                        pos_r68 = None
                        logger.warning(
                            "Failed localization for %s has no valid candidate "
                            "coordinates; region retains the ROI position "
                            "with an orange diamond and no error circle.", source_name,
                        )
                if pos_r68 is not None:
                    handle.write(
                        f"circle({ra:.6f},{dec:.6f},{pos_r68:.6f}d) "
                        f"# color={'orange' if failed else 'yellow'} dash=1 text={{}}\n"
                    )
                else:
                    logger.warning(
                        "No pos_r68 available for point source %s; writing center only.",
                        source_name,
                    )
            else:
                r68 = extension_r68(extension_results.get(source_name))
                if r68 is None:
                    logger.warning(
                        "No best-fit extension result for %s with spatial model %s; "
                        "writing center only.",
                        source_name,
                        spatial_model,
                    )
                else:
                    handle.write(
                        f"circle({ra:.6f},{dec:.6f},{r68:.6f}d) "
                        "# color=cyan text={}\n"
                    )

            handle.write(
                f"point({ra:.6f},{dec:.6f}) "
                f"# point={marker} color={color} text={{{source_name}}}\n"
            )

    logger.info("DS9 region written: %s", region_file)


# 导出最终空间模型供后续 gtlike 使用。
# Export the final spatial model for gtlike.
def write_final_products(
    gta,
    source_configs,
    outdir,
    output_config,
    localization_results=None,
    extension_results=None,
):
    """Write the final Fermipy XML model and matching DS9 region file."""

    model_name = Path(
        output_config.get("model_name", "spatial_fit_final")
    ).stem
    region_name = output_config.get(
        "region_file",
        f"{model_name}.reg",
    )

    previous_models = set(outdir.glob(f"{model_name}*.xml"))
    gta.write_roi(model_name, make_plots=False)

    # Fermipy commonly appends an iteration suffix such as ``_00`` to the
    # XML it writes.  Keep a stable, tag-specific XML filename for the next
    # gtlike stage while retaining Fermipy's other products unchanged.
    model_file = outdir / f"{model_name}.xml"
    created_models = set(outdir.glob(f"{model_name}*.xml")) - previous_models
    written_models = created_models or set(outdir.glob(f"{model_name}_*.xml"))
    # 处理 Fermipy 自动追加的迭代编号，统一下游文件名。
    # Normalize iteration suffixes for downstream readers.
    if written_models:
        written_model = max(written_models, key=lambda path: path.stat().st_mtime)
        if written_model != model_file:
            written_model.replace(model_file)
            logger.info("Normalized Fermipy XML name: %s", model_file)
    region_file = outdir / region_name

    write_ds9_regions(
        gta,
        source_configs,
        region_file,
        localization_results,
        extension_results,
    )

    logger.info("Final ROI model: %s", model_file)
    logger.info("Final DS9 region: %s", region_file)


# 解析单次空间拟合的选项。
# Parse options for one spatial fit.
def parse_args():
    parser = argparse.ArgumentParser(prog="fermiflow spatial", description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="Spatial-fit YAML with the ROI and sources to fit.")
    parser.add_argument(
        "--model-policy", type=Path,
        help="Optional standalone YAML policy used to create edited catalog XML files.",
    )
    return parser.parse_args()


# 将相对路径锚定到指定目录。
# Resolve relative paths against the given directory.
def resolve_path(value, base_dir):
    """Resolve one path relative to the YAML file directory."""
    if value is None or not isinstance(value, str):
        return value

    path = Path(value).expanduser()
    return str(path if path.is_absolute() else (base_dir / path).resolve())


# 在 Fermipy 切换工作目录前整理输入路径。
# Resolve input files before Fermipy changes directories.
def resolve_fermipy_paths(config, base_dir):
    """Resolve only the path-like Fermipy configuration fields."""
    config = copy.deepcopy(config)

    for key in ("evfile", "scfile", "ltcube"):
        if key in config.get("data", {}):
            config["data"][key] = resolve_path(config["data"][key], base_dir)

    scfile = config.get("data", {}).get("scfile")
    if scfile and has_magic(scfile):
        matches = sorted(path for path in glob(scfile) if Path(path).is_file())
        if not matches:
            raise FileNotFoundError(f"No spacecraft FITS matches: {scfile}")
        if len(matches) > 1:
            raise ValueError(f"Multiple spacecraft FITS match {scfile}: {', '.join(matches)}")
        config["data"]["scfile"] = matches[0]

    for key in ("galdiff", "isodiff"):
        if key in config.get("model", {}):
            config["model"][key] = resolve_path(config["model"][key], base_dir)

    catalogs = config.get("model", {}).get("catalogs", [])
    config["model"]["catalogs"] = [
        resolve_path(path, base_dir) for path in catalogs
    ]

    return config


# 将参数策略应用到空间拟合使用的源表。
# Apply parameter policies to the spatial input catalog.
def apply_spatial_model_edit(fermipy_config, policy, outdir):
    """Replace XML catalog paths with policy-edited copies for this run."""
    if not policy or policy.get("enabled", True) is False:
        return fermipy_config

    policy = copy.deepcopy(policy)
    input_dir = outdir / "model_inputs"
    catalogs = fermipy_config.get("model", {}).get("catalogs", [])
    edited_catalogs = []
    for catalog in catalogs:
        catalog = Path(catalog)
        output_model = input_dir / default_output_path(catalog).name
        _, original_free_parameters, free_parameters = apply_model_policy(
            catalog, output_model, policy
        )
        logger.info("Model policy applied: %s -> %s", catalog, output_model)
        logger.info(
            "Free parameters in edited model: %d -> %d",
            original_free_parameters,
            free_parameters,
        )
        edited_catalogs.append(str(output_model))

    fermipy_config["model"]["catalogs"] = edited_catalogs
    return fermipy_config



# 根据源形态选择点源定位或延展扫描。
# Choose localization or an extension scan by morphology.
def run_source_spatial_fit(
    gta,
    source_config,
    extension_defaults=None,
    localization_defaults=None,
):
    """Run one configured point-source localization or extension fit."""
    source_name = source_config["name"]
    spatial_model = source_config.get("spatial_model", "PointSource")

    if source_name not in gta.roi:
        logger.warning("Source not found in ROI, skipped: %s", source_name)
        return None, None

    gta.fit(**source_config.get("fit", {}))

    if spatial_model == "PointSource":
        options = {
            "update": True,
            "make_plots": True,
            "fix_shape": True,
            "dtheta_max": 1.0,
            "nstep": 20,
        }
        options.update(localization_defaults or {})
        options.update(source_config.get("localization", {}))

        logger.info("Localizing point source: %s", source_name)
        localization_result = gta.localize(source_name, **options)
        # 即使定位失败也同步有效候选坐标，并记录警告。
        # Propagate valid failed-fit coordinates and log the failure.
        if localization_result and any(
            key in localization_result and not bool(localization_result[key])
            for key in ("fit_success", "fit_inbounds")
        ):
            # Adopt the returned candidate in the live likelihood as well as
            # the ROI, so source maps and all downstream XMLs stay consistent.
            ra = float(localization_result["ra"])
            dec = float(localization_result["dec"])
            if not (isfinite(ra) and isfinite(dec) and -90 <= dec <= 90):
                raise ValueError(f"No valid failed-localization candidate for {source_name}")
            gta.set_source_morphology(
                source_name, spatial_model="PointSource",
                spatial_pars={"ra": ra % 360, "dec": dec},
            )
            logger.warning(
                "Adopting failed-localization candidate for %s in the model: "
                "RA=%.6f Dec=%.6f; this is not a successful localization.",
                source_name, ra % 360, dec,
            )
        extension_result = None

    else:
        # 延展源默认同时拟合中心和宽度。
        # Fit centroid and width together by default for extended sources.
        options = {
            "spatial_model": spatial_model,
            "update": True,
            "make_plots": False,
            "make_tsmap": False,
            "fit_position": True,
            "fix_shape": True,
            "free_background": True,
            "width_min": 0.05,
            "width_max": 1.5,
            "width_nstep": 30,
        }
        options.update(extension_defaults or {})
        options.update(source_config.get("extension", {}))

        logger.info(
            "Fitting %s with %s spatial model.",
            source_name,
            spatial_model,
        )
        extension_result = gta.extension(source_name, **options)
        localization_result = None

    gta.fit(**source_config.get("fit", {}))
    return localization_result, extension_result


# 加载配置并准备 Fermipy 分析环境。
# Load settings and prepare the Fermipy analysis.
def main():
    args = parse_args()
    log_file = configure_logger(logger, "../logs", "fit_spatial")
    logger.info("Log file: %s", log_file)
    config_file = args.config.expanduser().resolve()

    with config_file.open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle)

    selection = config["fermipy"].get("selection", {})
    tmin, tmax = selection.get("tmin"), selection.get("tmax")
    if type(tmin) not in (int, float) or type(tmax) not in (int, float):
        raise ValueError("Set fermipy.selection.tmin and tmax to Fermi MET seconds.")
    if not (isfinite(tmin) and isfinite(tmax) and tmin < tmax):
        raise ValueError("Require finite Fermi MET times with tmin < tmax.")

    base_dir = config_file.parent
    fermipy_config = resolve_fermipy_paths(config["fermipy"], base_dir)

    outdir = Path(resolve_path(config["output"], base_dir))
    outdir.mkdir(parents=True, exist_ok=True)
    fermipy_config.setdefault("fileio", {})
    fermipy_config["fileio"]["outdir"] = str(outdir)
    fermipy_config = apply_spatial_model_edit(
        fermipy_config,
        load_model_policy(args.model_policy) if args.model_policy else None,
        outdir,
    )

    fit_options = fermipy_config.get("optimizer", {})
    extension_defaults = fermipy_config.get("extension", {})
    localization_defaults = fermipy_config.get("localize", {})
    sources = config.get("sources", [])

    output_config = config.get("outputs", {})

    logger.info("Configuration: %s", config_file)
    logger.info("Output directory: %s", outdir)
    logger.info("Configured spatial sources: %d", len(sources))

    from fermipy.gtanalysis import GTAnalysis

    gta = GTAnalysis(fermipy_config, logging={"verbosity": 3})
    gta.setup()
    gta.print_roi()
    # 根据配置决定是否删除低 TS 源。
    # Optionally prune low-TS sources.
    if config.get("options", {}).get("delete_low_ts_sources", True):
        gta.delete_sources(
            minmax_ts=[None, 1],
            exclude=["gll_iem_v07", "iso_P8R3_SOURCE_V3_v1"],
        )
    gta.fit()
    gta.print_params(True)
    gta.write_roi("fit_model", make_plots=True)

    localization_results = {}
    extension_results = {}
    # 按配置顺序更新各源的空间模型。
    # Update source morphologies in configuration order.
    for source_config in sources:
        source_config = copy.deepcopy(source_config)
        source_config.setdefault("fit", fit_options)
        localization_result, extension_result = run_source_spatial_fit(
            gta,
            source_config,
            extension_defaults,
            localization_defaults,
        )
        if localization_result is not None:
            localization_results[source_config["name"]] = localization_result
        if extension_result is not None:
            extension_results[source_config["name"]] = extension_result
        
    write_final_products(
        gta,
        sources,
        outdir,
        output_config,
        localization_results,
        extension_results,
    )
    logger.info("Spatial fitting completed.")


if __name__ == "__main__":
    raise SystemExit(run_with_error_logging(main, logger, "fit_spatial_error"))
