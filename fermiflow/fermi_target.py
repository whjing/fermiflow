import os
from pathlib import Path
from pprint import pformat
from .edit_model import read_ts_values
import gt_apps as my_apps
from LATSourceModel import SourceList
from GtApp import GtApp
import numpy as np
import subprocess
import logging
from glob import glob
import xml.etree.ElementTree as ET

import pyLikelihood
from BinnedAnalysis import BinnedAnalysis, BinnedObs
from UpperLimits import UpperLimits


# The command-line runner configures handlers, filename, and timestamps.
logger = logging.getLogger("FermiAnalysis")
print = logger.info


class FermiTarget:
    # 保存观测设置，统一构造后续工具共用的文件路径。
    # Store observation settings and derive paths shared by the tools.
    def __init__(
        self,
        name,
        c_ra="INDEF",
        c_dec="INDEF",
        rad="INDEF",
        tmin="INDEF",
        tmax="INDEF",
        emin="INDEF",
        emax="INDEF",
        zmax=90,
        evclass=128,
        evtype=3,
        dir_template=None,
        dir_rawdata=None,
        dir_products=None,
        file_catalog=None,
        file_diffuse=None,
        file_pointsrc=None,
        file_evtlist="binned_events.txt",
        irfs="P8R3_SOURCE_V3",
        path_ltcube=None,
        path_model_input=None,
        mapsize_deg=20.0,
        binsz=0.1,
    ):
        """
        初始化 Fermi 数据对象，集中管理所有的固有物理参数和输入输出文件命名
        """
        # set logger

        # --- 物理与观测参数 ---
        self.name = name
        self.ra = c_ra
        self.dec = c_dec
        self.rad = rad
        self.tmin = tmin
        self.tmax = tmax
        self.emin = emin
        self.emax = emax
        self.zmax = zmax
        self.evclass = evclass
        self.evtype = evtype

        #
        self.enumbins = round(10 * np.log10(emax / emin))
        print(f"Energy bins configured: {self.enumbins} (range: {self.emin}-{self.emax} MeV)")

        self.mapsize_deg = float(mapsize_deg)
        self.binsz = float(binsz)

        # 由角尺度计算像素数，排除空网格。
        # Convert angular dimensions to a nonempty pixel grid.
        if self.mapsize_deg <= 0 or self.binsz <= 0:
            raise ValueError("mapsize_deg and binsz must be positive.")

        self.nxpix = int(round(self.mapsize_deg / self.binsz))
        self.nypix = self.nxpix

        if self.nxpix < 1:
            raise ValueError("Map dimensions must be at least one pixel.")

        # setup
        self.irfs = irfs  
        self.dir_template = dir_template
        self.dir_rawdata = dir_rawdata
        sc_files = glob(os.path.join(self.dir_rawdata, "*SC*.fits")) #传入飞船文件

        self.path_sc = sc_files[0]

        self.file_evtlist = file_evtlist
        self.path_evtlist = None

        # model file
        self.path_catalog = os.path.join(self.dir_template, file_catalog)
        self.path_diffuse = os.path.join(self.dir_template, file_diffuse)
        self.path_pointsrc = os.path.join(self.dir_template, file_pointsrc)

        # output file path
        self.dir_products = dir_products
        os.makedirs(self.dir_products, exist_ok=True)  # 确保输出目录存在

        self.path_filtered = os.path.join(
            self.dir_products, f"{self.name}_filtered.fits"
        )  # filtered event file path
        self.path_gti = os.path.join(
            self.dir_products, f"{self.name}_gti.fits"
        )  # gti file path
        self.path_cmap = os.path.join(
            self.dir_products, f"{self.name}_cmap.fits"
        )  # counts map file path
        self.path_ccube = os.path.join(
            self.dir_products, f"{self.name}_ccube.fits"
        )  # exposure cube file path
        if path_model_input is not None and os.path.exists(path_model_input):
            self.path_model_input = path_model_input
            print(f"[{self.name}] Using pre-existing model input {self.path_model_input}")
        else:
            self.path_model_input = os.path.join(
                self.dir_products, f"{self.name}_model_16yr.xml"
            )  # 4FGL XML 模型文件路径

        self.path_srcmaps = os.path.join(
            self.dir_products, f"{self.name}_srcmaps.fits"
        )  # source maps file path

        # 复用指定的活时立方体，缺失时在该路径生成。
        # Reuse the configured livetime cube or create it at the same path.
        # Keep a configured ltcube in the project data directory.  When it
        # does not exist yet, gtltcube will create it at this exact path.
        if path_ltcube is not None:
            self.path_ltcube = os.path.abspath(os.path.expanduser(path_ltcube))
            if os.path.exists(self.path_ltcube):
                print(f"[{self.name}] Using pre-existing ltcube {self.path_ltcube}")
        else:
            self.path_ltcube = os.path.join(
                self.dir_products, f"{self.name}_ltcube.fits"
            )  # livetime cube file path

        os.makedirs(os.path.dirname(self.path_ltcube), exist_ok=True)

        # binned exposure map file path 
        self.path_bexpmap = os.path.join(self.dir_products, f"{self.name}_bexpmap.fits")

    # 执行外部工具并将输出逐行转入项目日志。
    # Stream external tool output into the project log.
    def _call(self, tool_obj):
        """
        通用工具运行器：负责提取命令、执行、并【实时】把 C++ 输出抓进 Python 日志和终端
        """
        cmd = tool_obj.command()
        logger.info(f"[RUN] Executing command: {cmd}")

        process = subprocess.Popen(
            cmd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,  # 1 表示行缓冲，即遇到换行符就立刻推出来
        )

        for line in process.stdout:
            clean_line = line.strip()
            if clean_line:
                logger.info(f"{clean_line}")

        process.wait()

        # check if the command was successful
        if process.returncode != 0:
            raise subprocess.CalledProcessError(process.returncode, cmd)

    # 核对原始数据是否齐全。
    # Check the raw data inputs.
    def exam_rawdata(self):
        """Check the raw data directory structure and file naming conventions."""
        print(f"[{self.name}] [RUN] Checking raw data directory structure and file naming conventions...")
        if not os.path.isdir(self.dir_rawdata):
            raise FileNotFoundError(
                f"Raw data directory does not exist: {self.dir_rawdata}"
            )

        # Check if the required files exist
        required_files = [
            self.path_sc,
            self.path_catalog,
            self.path_diffuse,
            self.path_pointsrc,
        ]
        for f in required_files:
            if not os.path.exists(f):
                raise FileNotFoundError(f"Missing required input file: {f}")

        print(f"[DONE] Raw data directory structure and file naming conventions check passed.\n")

    # 把事件文件路径汇总为 gtselect 的输入列表。
    # Write an event list for gtselect.
    def export_evtlist(self, dir_rawdata=None):
        """生成包含所有原始事件文件的列表 (txt)"""
        self.path_evtlist = os.path.join(self.dir_rawdata, self.file_evtlist)

        os.system(f"ls -1 {self.dir_rawdata}/*PH*.fits > {self.path_evtlist}")

        print(f"[DONE] Event list file generated: {self.path_evtlist}\n")

        return self.path_evtlist

    # 初筛使用原始事件列表，分能段时从已有 GTI 文件继续筛选。
    # Select events from raw files or narrow an existing GTI selection.
    def run_gtselect(self, startfrom = "evtlist"):
        if self.path_evtlist and startfrom == "evtlist":
            logger.info(f"Using event list file as input for gtselect: {self.path_evtlist}")
            my_apps.filter["infile"] = self.path_evtlist
        elif self.path_gti and startfrom == "gti":
            logger.info(f"Using GTI file as input for gtselect: {self.path_gti}")
            my_apps.filter["infile"] = self.path_gti
        else:
            raise ValueError("No input file available for gtselect.")
        
        """执行 gtselect (通常不接收额外参数，全靠自身属性)"""
        print(f"[RUN] Starting gtselect...")
        my_apps.filter["evclass"] = self.evclass
        my_apps.filter["evtype"] = self.evtype
        
        my_apps.filter["outfile"] = self.path_filtered
        my_apps.filter["ra"] = self.ra
        my_apps.filter["dec"] = self.dec
        my_apps.filter["rad"] = self.rad
        my_apps.filter["tmin"] = self.tmin
        my_apps.filter["tmax"] = self.tmax
        my_apps.filter["emin"] = self.emin
        my_apps.filter["emax"] = self.emax
        my_apps.filter["zmax"] = self.zmax
        self._call(my_apps.filter)
        print(f"[DONE] gtselect finished.\n")

    # 按航天器状态和数据质量筛选有效观测时间。
    # Filter good time intervals by spacecraft state and data quality.
    def run_gtmktime(self, filter_exp="(DATA_QUAL>0)&&(LAT_CONFIG==1)", roicut="no"):
        """Execute gtmktime"""
        print(f"[RUN] Starting gtmktime...")
        my_apps.maketime["scfile"] = self.path_sc
        my_apps.maketime["filter"] = filter_exp
        my_apps.maketime["roicut"] = roicut
        my_apps.maketime["evfile"] = self.path_filtered
        my_apps.maketime["outfile"] = self.path_gti
        self._call(my_apps.maketime)
        print(f"[DONE] gtmktime finished.\n")

    # 将光子投影到二维计数图。
    # Bin photons into a two-dimensional counts map.
    def run_gtbin_cmap(
        self, proj="AIT", coordsys="CEL", axisrot=0.0):
        """执行 gtbin 生成 2D 计数图 (像素大小、投影方式作为可变参数)"""
        print(f"[RUN] Starting gtbin (count map generation)...")
        my_apps.evtbin["algorithm"] = "CMAP"
        my_apps.evtbin["evfile"] = self.path_gti
        my_apps.evtbin["outfile"] = self.path_cmap
        my_apps.evtbin["scfile"] = "None"
        my_apps.evtbin["nxpix"] = self.nxpix
        my_apps.evtbin["nypix"] = self.nypix
        my_apps.evtbin["binsz"] = self.binsz
        my_apps.evtbin["coordsys"] = coordsys
        my_apps.evtbin["xref"] = self.ra
        my_apps.evtbin["yref"] = self.dec
        my_apps.evtbin["axisrot"] = axisrot
        my_apps.evtbin["proj"] = proj
        my_apps.evtbin["enumbins"] = self.enumbins
        self._call(my_apps.evtbin)

    # 增加能量轴，生成分箱似然分析需要的计数立方体。
    # Add an energy axis to build the counts cube for binned fits.
    def run_gtbin_ccube(
        self, proj="AIT", coordsys="CEL", ebinalg="LOG"
    ):
        """执行 gtexpcube 生成曝光/活时立方体"""
        print("[RUN] Starting gtbin (counts cube generation)...")
        my_apps.evtbin["algorithm"] = "CCUBE"
        my_apps.evtbin["evfile"] = self.path_gti
        my_apps.evtbin["outfile"] = self.path_ccube
        my_apps.evtbin["scfile"] = "None"
        my_apps.evtbin["nxpix"] = self.nxpix
        my_apps.evtbin["nypix"] = self.nypix
        my_apps.evtbin["binsz"] = self.binsz
        my_apps.evtbin["coordsys"] = coordsys
        my_apps.evtbin["xref"] = self.ra
        my_apps.evtbin["yref"] = self.dec
        my_apps.evtbin["proj"] = proj
        my_apps.evtbin["ebinalg"] = ebinalg
        my_apps.evtbin["emin"] = self.emin
        my_apps.evtbin["emax"] = self.emax
        my_apps.evtbin["enumbins"] = self.enumbins
        self._call(my_apps.evtbin)
        print("[DONE] gtbin counts cube generation finished.\n")

    # 准备分析依赖的模型文件。
    # Prepare model files required by the analysis.
    def download_models(
        self,
        url="https://fermi.gsfc.nasa.gov/ssc/data/access/lat/fl16y/gll_psc_16yr_v38.xml",
    ):
        """使用 wget 下载背景模型或星表"""
        print(f"[RUN] Downloading model file...")
        os.system(f"wget -c {url} -P {self.dir_rawdata}")
        print(f"[DONE] Model file download finished.\n")

    # 读取 XML 参数时考虑 scale 对物理值的影响。
    # Account for XML scale when reading physical values.
    @staticmethod
    def _xml_parameter_value(parameters, name):
        """Return the physical XML parameter value, including its scale."""
        parameter = parameters.get(name)
        if parameter is None:
            return None

        try:
            return float(parameter.get("value")) * float(parameter.get("scale", "1"))
        except (TypeError, ValueError):
            return None

    # 从模型生成 CARTA 区域，区分点源和延展源。
    # Build CARTA regions that distinguish point and extended sources.
    def write_carta_regions_from_model(self, model_file, region_file, catalog_sources=None):
        """Write CARTA markers for point, radial, and catalog map sources."""
        catalog_sources = catalog_sources or {}
        root = ET.parse(model_file).getroot()
        lines = [
            "# Region file format: DS9 version 4.1",
            "global color=cyan width=1 font=\"helvetica 10 normal\"",
            "fk5",
        ]
        point_count = 0
        extended_count = 0
        map_count = 0
        skipped = []

        for source in root.findall("source"):
            spatial_model = source.find("spatialModel")
            if spatial_model is None:
                continue

            parameters = {
                parameter.get("name"): parameter
                for parameter in spatial_model.findall("parameter")
            }
            ra = self._xml_parameter_value(parameters, "RA")
            dec = self._xml_parameter_value(parameters, "DEC")
            source_name = source.get("name", "unnamed").replace("{", "(").replace("}", ")")
            model_type = spatial_model.get("type", "")

            if model_type == "SpatialMap":
                coordinates = catalog_sources.get(source.get("name"), source.attrib)
                try:
                    map_ra = float(coordinates.get("RA"))
                    map_dec = float(coordinates.get("DEC"))
                except (TypeError, ValueError):
                    map_ra, map_dec = ra, dec

                if (
                    map_ra is not None and map_dec is not None
                    and np.isfinite(map_ra) and -90 <= map_dec <= 90
                ):
                    lines.append(
                        f"point({map_ra:.8f},{map_dec:.8f}) # point=diamond text={{{source_name}}}"
                    )
                    map_count += 1
                else:
                    skipped.append(f"{source_name} (SpatialMap without coordinates)")
                continue

            if ra is None or dec is None:
                if model_type not in {"SkyDirFunction", "PointSource"}:
                    skipped.append(f"{source_name} ({model_type or 'unknown spatial model'})")
                continue

            if model_type in {"SkyDirFunction", "PointSource"}:
                lines.append(f"point({ra:.8f},{dec:.8f}) # point=cross text={{{source_name}}}")
                point_count += 1
                continue

            if model_type == "RadialGaussian":
                sigma = self._xml_parameter_value(parameters, "Sigma")
                r68 = None if sigma is None else sigma * np.sqrt(-2.0 * np.log(1.0 - 0.68))
            elif model_type == "RadialDisk":
                radius = self._xml_parameter_value(parameters, "Radius")
                r68 = None if radius is None else radius * np.sqrt(0.68)
            else:
                r68 = None

            if r68 is None or r68 <= 0:
                skipped.append(f"{source_name} ({model_type or 'unknown spatial model'})")
                continue

            lines.append(f"point({ra:.8f},{dec:.8f}) # point=cross text={{{source_name}}}")
            lines.append(f"circle({ra:.8f},{dec:.8f},{r68:.8f}d) # text={{{source_name} r68}}")
            extended_count += 1

        with open(region_file, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

        print(
            f"[DONE] CARTA region file written: {region_file} "
            f"({point_count} point, {extended_count} radial, {map_count} SpatialMap sources)."
        )
        if skipped:
            logger.info(
                "Skipped %d source(s) without a supported region representation: %s",
                len(skipped),
                "; ".join(skipped),
            )

    # 根据源表和观测范围构造初始 XML。
    # Build the initial XML from the catalog and observation region.
    def run_make4FGLxml(
        self,
        DR=4,
        free_radius=5,
        max_free_radius=5,
        sigma_to_free=5,
        variable_free=True,
    ):

        print(f"[RUN] Generating 4FGL XML model...")

        # 替换掉了硬编码的 PG1553，全部使用对象的属性
        source_list = SourceList(
            catalog_file=self.path_catalog,
            ROI=self.path_gti,
            output_name=self.path_model_input,  # 生成的 XML 模型文件路径
            DR=DR,
        )
        # Generate one CARTA-compatible region file directly from the finished
        # XML.  LATSourceModel's built-in region output treats all catalogue
        # sources as points, so it is unsuitable for extended-source work.
        model_dir = os.path.dirname(self.path_model_input)
        model_name = os.path.basename(self.path_model_input)
        carta_name = f"ROI_{model_name.replace('.xml', '_carta.reg')}"
        file_carta = os.path.join(model_dir, carta_name)

        source_list.make_model(
            galactic_file=self.path_diffuse,
            isotropic_file=self.path_pointsrc,
            free_radius=free_radius,
            max_free_radius=max_free_radius,
            sigma_to_free=sigma_to_free,
            variable_free=variable_free,
            galactic_index_free=False,
            make_region=False,
        )

        self.write_carta_regions_from_model(
            model_file=self.path_model_input,
            region_file=file_carta,
            catalog_sources=source_list.sources,
        )
        print(f"[{self.name}] [DONE] 4FGL XML model generated: {self.path_model_input}\n")

    # 检查自由参数数量是否超过设定上限。
    # Check the free parameter count against the configured limit.
    def check_free_params(self, max_free=70):
        """
        检查输入 XML 模型中的自由参数数量，如果超过 max_free 则抛出异常暂停流水线。
        """
        xml_file = self.path_model_input
        print(f"[RUN] Checking free parameters in {xml_file}...")

        try:
            tree = ET.parse(xml_file)
            root = tree.getroot()
        except Exception as e:
            raise RuntimeError(f"Failed to parse XML file {xml_file}: {e}")

        free_count = 0
        # 遍历所有的 parameter 标签
        for param in root.iter("parameter"):
            if param.get("free") == "1":
                free_count += 1

        print(f"[{self.name}] Total free parameters found: {free_count}")

        if free_count > max_free:
            raise RuntimeError(
                f"Number of free parameters ({free_count}) exceeds the safe limit of {max_free}. Pipeline halted to prevent MINUIT crash."
            )

        print(f"[DONE] Parameter check passed. Safe to run gtlike.\n")

    # 统计不同入射角的有效观测时间。
    # Accumulate livetime as a function of incidence angle.
    def run_gtltcube(self, zmax=90, dcostheta=0.025, binsz=1):
        """
        6. compute livetimes and exposure
        """
        my_apps.expCube["evfile"] = self.path_gti
        my_apps.expCube["scfile"] = self.path_sc
        my_apps.expCube["outfile"] = self.path_ltcube

        my_apps.expCube["zmax"] = zmax
        my_apps.expCube["dcostheta"] = dcostheta
        my_apps.expCube["binsz"] = binsz
        self._call(my_apps.expCube)
        print(f"[DONE] gtltcube finished. Saved as: {self.path_ltcube}\n")

    # 将活时和仪器响应结合，生成分箱曝光图。
    # Combine livetime and the instrument response into binned exposure.
    def run_gtexpcube2(
        self,
        cmap="none",
        nxpix=3600,
        nypix=1800,
        binsz=0.1,
        axisrot=0,
        proj="AIT",
        coordsys="CEL",
    ):
        """
        7. compute exposure map: for all sky
        can also be excuted with a counts map
        P8R3_SOURCE_V3： response function
        """
        expCube2 = GtApp("gtexpcube2", "Likelihood")
        expCube2["infile"] = self.path_ltcube
        expCube2["cmap"] = self.path_ccube
        expCube2["outfile"] = self.path_bexpmap
        expCube2["irfs"] = self.irfs
        expCube2["evtype"] = self.evtype
        expCube2["nxpix"] = nxpix
        expCube2["nypix"] = nypix
        expCube2["binsz"] = binsz
        expCube2["coordsys"] = coordsys
        expCube2["xref"] = self.ra
        expCube2["yref"] = self.dec
        expCube2["axisrot"] = axisrot
        expCube2["proj"] = proj
        expCube2["emin"] = self.emin
        expCube2["emax"] = self.emax
        expCube2["enumbins"] = self.enumbins
        self._call(expCube2)

    # 利用输入模型和曝光计算逐源预测计数图。
    # Compute predicted count maps for the sources in the model.
    def run_gtsrcmaps(self, input_model, output_srcmaps=None):
        """
        Generate source maps using an explicitly specified XML model.
        """

        if not os.path.exists(input_model):
            raise FileNotFoundError(f"Input XML model does not exist: {input_model}")

        if output_srcmaps is None:
            output_srcmaps = self.path_srcmaps

        logger.info("[RUN] Starting gtsrcmaps...")
        logger.info(f"Input model : {input_model}")
        logger.info(f"Output maps : {output_srcmaps}")

        my_apps.srcMaps["expcube"] = self.path_ltcube
        my_apps.srcMaps["cmap"] = self.path_ccube
        my_apps.srcMaps["srcmdl"] = input_model
        my_apps.srcMaps["outfile"] = output_srcmaps
        my_apps.srcMaps["bexpmap"] = self.path_bexpmap
        my_apps.srcMaps["irfs"] = self.irfs

        self._call(my_apps.srcMaps)

        logger.info(f"[DONE] gtsrcmaps finished: {output_srcmaps}")

        return output_srcmaps

    # 为一次命令行拟合指定优化器、数据和输出文件。
    # Configure the optimizer, data and outputs for one gtlike pass.
    def run_gtlike(
        self,
        input_model,
        output_model,
        optimizer="DRMNFB",
        srcmaps=None,
        statistic="BINNED",
    ):
        """
        Run gtlike with explicitly specified input/output XML models.
        """

        if not os.path.exists(input_model):
            raise FileNotFoundError(f"Input XML model does not exist: {input_model}")

        if srcmaps is None:
            srcmaps = self.path_srcmaps

        if not os.path.exists(srcmaps):
            raise FileNotFoundError(f"Source maps do not exist: {srcmaps}")

        output_base = os.path.splitext(output_model)[0]
        results_file = output_base + "_results.dat"
        specfile = output_base + "_spec.fits"

        logger.info("[RUN] Starting gtlike...")
        logger.info(f"Optimizer    : {optimizer}")
        logger.info(f"Input model  : {input_model}")
        logger.info(f"Output model : {output_model}")
        logger.info(f"Source maps  : {srcmaps}")

        gtlike = GtApp("gtlike", "Likelihood")

        gtlike["sfile"] = output_model
        gtlike["statistic"] = statistic
        gtlike["expcube"] = self.path_ltcube
        gtlike["srcmdl"] = input_model
        gtlike["cmap"] = srcmaps
        gtlike["bexpmap"] = self.path_bexpmap
        gtlike["irfs"] = self.irfs
        gtlike["optimizer"] = optimizer
        gtlike["results"] = results_file
        gtlike["specfile"] = specfile

        self._call(gtlike)

        if not os.path.exists(output_model):
            raise RuntimeError(
                f"gtlike finished but output model was not created: " f"{output_model}")

        logger.info(f"[DONE] gtlike ({optimizer}) finished: {output_model}")

        return output_model

    def _export_source_ts(self, like, model_file, output, fluxes, ret_code):
        """Merge CLI TS with Python scans, preserving per-source provenance."""
        cli_file = Path(model_file).with_name(Path(model_file).stem + "_results.dat")
        cli_ts = read_ts_values(cli_file)
        if not cli_ts:
            logger.warning("No usable TS entries found in %s", cli_file)
        backgrounds = {Path(path).stem for path in (self.path_diffuse, self.path_pointsrc) if path}
        records = {}
        scan = []

        # 弥散背景与延展源都可能标为 DiffuseSource，需区分空间模板。
        # Distinguish extended sources from diffuse backgrounds by spatial type.
        for source in ET.parse(model_file).getroot().findall("source"):
            name = source.get("name")
            spatial = source.find("spatialModel")
            shape = spatial.get("type") if spatial is not None else None
            if name in backgrounds or shape in {"MapCubeFunction", "ConstantValue"}:
                continue
            ts = cli_ts.get(name)
            if ts is not None and np.isfinite(ts):
                records[name] = {"TS value": float(ts), "TS origin": "gtlike MINUIT"}

            # 全固定的延展源只保留已有 TS，即使列入汇总也不重新扫描。
            # Keep existing TS for fixed extended sources without rescanning them.
            extended = source.get("type") == "DiffuseSource"
            if extended and not any(p.get("free") == "1" for p in source.iter("parameter")):
                if name in fluxes:
                    logger.info("Skipping TS for %s: all extended-source parameters fixed", name)
                continue
            if name in fluxes or (extended and name not in records):
                scan.append(name)

        # 只重算指定源及缺少 TS 的延展源。已有的命令行结果保留作对照。
        # Rescan requested sources and missing extended sources, retaining prior TS.
        values = {}
        for name in scan:
            ts = float(like.Ts(name, reoptimize=True, verbosity=0))
            if not np.isfinite(ts):
                raise ValueError(f"Nonfinite pyLikelihood TS for {name}")
            values[name] = ts
            record = {"TS value": ts, "TS origin": "pyLikelihood",
                      "MINUIT return code": int(ret_code)}
            if name in records:
                record["gtlike TS"] = records[name]["TS value"]
            if name in fluxes:
                for key, value in zip(("Photon flux", "Photon flux error",
                                       "Energy flux", "Energy flux error"), fluxes[name]):
                    record[key] = float(value) if np.isfinite(value) else None
                record["Photon flux unit"] = "ph cm^-2 s^-1"
                record["Energy flux unit"] = "MeV cm^-2 s^-1"
                record["Energy range (MeV)"] = (float(self.emin), float(self.emax))
            else:
                logger.info("Supplemental extended-source TS for %s: %.3f", name, ts)
            records[name] = record

        output.write_text(pformat(records, sort_dicts=False) + "\n", encoding="utf-8")
        logger.info("Merged TS results: %s (%d Python scans, %d sources)", output, len(scan), len(records))
        return values

    # 通过 Python 重新拟合，计算指定源的统计量。
    # Refit through Python to obtain statistics for selected sources.
    def print_fit_summary(self, model_file, srcmaps, summary_sources=None):
        """Print final likelihood, TS, fluxes, and spectra for selected sources."""

        if summary_sources is None:
            summary_sources = []
        elif isinstance(summary_sources, str):
            summary_sources = [summary_sources]

        summary_sources = list(dict.fromkeys(summary_sources))
        if not summary_sources:
            return {}

        obs = BinnedObs(
            srcMaps=srcmaps,
            expCube=self.path_ltcube,
            binnedExpMap=self.path_bexpmap,
            irfs=self.irfs,
        )

        like = BinnedAnalysis(obs, model_file, optimizer="MINUIT")

        missing_sources = set(summary_sources) - set(like.sourceNames())
        if missing_sources:
            raise ValueError(
                "Source(s) not found in model: "
                + ", ".join(sorted(missing_sources))
            )

        # fit_object = pyLikelihood.NewMinuit(like.logLike)
        fit_object = pyLikelihood.Minuit(like.logLike)
        like.fit(verbosity=0, covar=True, optObject=fit_object)

        ret_code = fit_object.getRetCode()
        if ret_code != 0:
            logger.warning(f"MINUIT return code: {ret_code}")

        # 在计算 TS 和上限前单独保存重拟合结果，保留命令行 MINUIT 文件。
        # Save the Python refit separately before TS and limit scans.
        # Save the Python refit's parameters before TS/upper-limit scans.
        # Keep the command-line MINUIT checkpoint unchanged.
        model_stem, model_ext = os.path.splitext(str(model_file))
        if model_stem.endswith("_minuit"):
            model_stem = model_stem[:-len("_minuit")]
        python_model = model_stem + "_pyLikelihood" + (model_ext or ".xml")
        like.logLike.writeXml(python_model)
        logger.info("pyLikelihood MINUIT refit XML: %s", python_model)

        neg_log_likelihood = -like.logLike.value()
        # 先取通量及误差，避免后续的 TS 和上限扫描影响误差读取。
        # Capture fluxes and errors before any TS or upper-limit scans.
        fluxes = {}
        for name in summary_sources:
            fluxes[name] = (
                like.flux(name, self.emin, self.emax),
                like.fluxError(name, self.emin, self.emax),
                like.energyFlux(name, self.emin, self.emax),
                like.energyFluxError(name, self.emin, self.emax),
            )

        results_path = Path(model_stem + "_pyLikelihood_results.dat")
        ts_values = self._export_source_ts(like, model_file, results_path, fluxes, ret_code)
        for source_name in summary_sources:
            if source_name not in ts_values:
                continue
            photon_flux, photon_flux_error, energy_flux, energy_flux_error = fluxes[source_name]
            ts_value = ts_values[source_name]

            upper_limit_text = ""
            # TS 低于 5 时尝试求光子通量上限，再按固定谱形换算。
            # For TS below 5, estimate a photon limit and convert assuming a fixed shape.
            if ts_value < 5:
                try:
                    upper_limits = UpperLimits(like)
                    photon_flux_ul, _ = upper_limits[source_name].compute(
                        emin=self.emin,
                        emax=self.emax,
                        delta=1.355,
                    )
                    # UpperLimits returns an integral photon-flux limit.  The
                    # SED plot also needs a corresponding energy-flux limit.
                    # In a bin fit the spectral shape is normally fixed, so
                    # the fitted energy/photon-flux ratio supplies the
                    # shape-dependent conversion without another likelihood
                    # scan.  Do not report an energy UL if that conversion is
                    # undefined.
                    energy_flux_ul = None
                    if photon_flux > 0 and energy_flux > 0:
                        energy_flux_ul = photon_flux_ul * energy_flux / photon_flux

                    upper_limit_text = (
                        f"\n95% photon-flux UL ({self.emin:g}-{self.emax:g} MeV): "
                        f"{photon_flux_ul:.4e} ph cm^-2 s^-1\n"
                    )
                    if energy_flux_ul is not None:
                        upper_limit_text += (
                            f"95% energy-flux UL ({self.emin:g}-{self.emax:g} MeV): "
                            f"{energy_flux_ul * 1.602176634e-6:.4e} "
                            "erg cm^-2 s^-1\n"
                        )
                except Exception as error:
                    logger.warning(
                        "Could not calculate 95%% upper limit for %s: %s",
                        source_name,
                        error,
                    )

            logger.info(
                f"-log(Likelihood): {neg_log_likelihood:.3f}\n"
                f"TS({source_name}): {ts_value:.3f}\n"
                f"Photon flux ({self.emin:g}-{self.emax:g} MeV): "
                f"({photon_flux:.4e} ± {photon_flux_error:.4e}) ph cm^-2 s^-1\n"
                f"Energy flux ({self.emin:g}-{self.emax:g} MeV): "
                f"({energy_flux * 1.602176634e-6:.4e} ± "
                f"{energy_flux_error * 1.602176634e-6:.4e}) erg cm^-2 s^-1\n"
                f"Spectral parameters:\n{like.model[source_name]}"
                f"{upper_limit_text}"
            )

        return ts_values

    # 每次拟合依次生成源图、初拟合模型和精拟合模型。
    # Generate source maps, then run the preliminary and final fits.
    def run_gtsrcmap_gtlike2(self, input_model, summary_sources=None):
        """
        Complete fitting workflow:

        input model
            -> gtsrcmaps
            -> gtlike (DRMNFB)
            -> gtlike (MINUIT)
        """
        # 如果input_model不是以input.xml结尾，报错
        if not input_model.endswith("_input.xml"):
            raise ValueError(
                f"Input model filename must end with '_input.xml', got: {input_model}"
            )

        # Define output filenames
        srcmaps = input_model.replace("_input.xml", "_srcmaps.fits")
        drmnfb_model = input_model.replace("_input.xml", "_drmnfb.xml")
        minuit_model = input_model.replace("_input.xml", "_minuit.xml")

        # Step 1: Generate source maps
        generated_srcmaps = self.run_gtsrcmaps(
            input_model=input_model,
            output_srcmaps=srcmaps,
        )

        # 先用 DRMNFB 寻找起点。
        # Use DRMNFB to initialize the fit.
        # Step 2: First likelihood fit with DRMNFB
        fitted_drmnfb = self.run_gtlike(
            input_model=input_model,
            output_model=drmnfb_model,
            optimizer="DRMNFB",
            srcmaps=generated_srcmaps,
        )

        # 将初拟合 XML 交给 MINUIT 继续优化。
        # Pass the preliminary XML to MINUIT for refinement.
        # Step 3: Second likelihood fit with MINUIT
        fitted_minuit = self.run_gtlike(
            input_model=fitted_drmnfb,
            output_model=minuit_model,
            optimizer="MINUIT",
            srcmaps=generated_srcmaps,
        )

        root = ET.parse(fitted_minuit).getroot()
        final_sources = {source.get("name") for source in root.findall("source")}

        if summary_sources is None:
            summary_sources = []
        elif isinstance(summary_sources, str):
            summary_sources = [summary_sources]

        available_summary_sources = []
        for source_name in dict.fromkeys(summary_sources):
            if source_name in final_sources:
                available_summary_sources.append(source_name)
            else:
                logger.warning(
                    "pyLikelihood source skipped: source '%s' is not in the final model.",
                    source_name,
                )

        self.print_fit_summary(
            model_file=fitted_minuit,
            srcmaps=generated_srcmaps,
            summary_sources=available_summary_sources,
        )

        logger.info("Model fitting workflow completed.")
        logger.info(f"Source maps : {generated_srcmaps}")
        logger.info(f"Final model : {fitted_minuit}")

        return fitted_minuit

    # 在指定天空网格上扫描候选源的 TS。
    # Scan the trial source across the requested sky grid.
    def run_gttsmap(
        self,
        statistic="BINNED",
        xsize=2,
        ysize=2,
        binsz=0.05,
        proj="AIT",
        coordsys="CEL",
        optimizer="MINUIT",
        path_model=None,
        path_tsmap=None,
        chatter=2,
    ):
        if not os.path.exists(path_model):
            raise FileNotFoundError(f"TS-map input model does not exist: {path_model}")
        logger.info("[RUN] Starting gttsmap...")
        logger.info(f"Input model : {path_model}")

        if path_tsmap is None:
            path_tsmap = path_model.replace(".xml", ".fits")
            logger.info(f"Output map  : {path_tsmap}")

        nxpix = int(xsize / binsz)
        nypix = int(ysize / binsz)
        logger.info(f"Generating {nxpix} * {nypix} image with pixel size of {binsz}")

        # 配置参数字典
        my_apps.TsMap["statistic"] = statistic
        my_apps.TsMap["scfile"] = self.path_sc  # spacecraft 文件
        my_apps.TsMap["evfile"] = self.path_gti  # 过滤好的事件文件
        my_apps.TsMap["cmap"] = self.path_ccube  # 3D Counts Cube
        my_apps.TsMap["bexpmap"] = self.path_bexpmap  # 曝光图
        my_apps.TsMap["expcube"] = self.path_ltcube  # 活时立方体
        my_apps.TsMap["srcmdl"] = path_model
        my_apps.TsMap["irfs"] = self.irfs
        my_apps.TsMap["optimizer"] = optimizer
        my_apps.TsMap["outfile"] = path_tsmap

        # 空间T格M置
        my_apps.TsMap["nxpix"] = nxpix
        my_apps.TsMap["nypix"] = nypix
        my_apps.TsMap["binsz"] = binsz
        my_apps.TsMap["coordsys"] = coordsys
        my_apps.TsMap["xref"] = self.ra
        my_apps.TsMap["yref"] = self.dec
        my_apps.TsMap["proj"] = proj
        my_apps.TsMap["chatter"] = (chatter)

        # 调用我们之前写好的拦截器，实时输出日志和进度！
        self._call(my_apps.TsMap)

        logger.info(f"[DONE] gttsmap finished. TS map saved as: {my_apps.TsMap['outfile']}\n")


__all__ = ["FermiTarget", "logger"]
