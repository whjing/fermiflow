# fermiflow

Fermi-LAT 分析工具：从数据下载、初始 gtlike 拟合、TS map、空间模型组合，到全能段谱型比较和分能段 SED。命令入口为 `fermiflow`，配置模板在 [`configs/`](configs/)，命令及其内部依赖在 [`fermiflow/`](fermiflow/)，[`scripts/`](scripts/) 中的独立工具仅随源码提供，不随 pip 安装。

## 安装与更新

在仓库目录中创建环境并安装：

```bash
mamba env create -f environment.yml
conda activate fermi
python -m pip install .
fermiflow --version
```

本地修改并 push 后，在超算的 `fermi` 环境更新安装：

```bash
python -m pip install --upgrade --force-reinstall --no-deps "git+https://github.com/whjing/fermiflow.git@main"
```

首次安装及环境说明见[安装与更新](docs/installation.md)。

## 项目目录

以下命令在分析项目的 `scripts/` 中运行：

```text
my_project/
├── config/                 # 项目、参数策略和 grid YAML
├── rawdata/                 # Photon、Spacecraft 与下载链接
├── shared/                  # 本项目 ltcube、初始 XML 和目录 region
├── products_1GeV-500GeV/           # 1–500 GeV 数据和空间分析
├── products_2GeV-500GeV/           # 2–500 GeV 数据和空间分析
├── products_100MeV-500GeV/         # 100 MeV–500 GeV 谱分析和 SED
├── figures/
├── logs/
└── scripts/                 # steps.sh、steps_spectral.sh 等项目脚本
```

公共源表和弥散背景放在 `archive_dir: ~/data/fermi`。`steps.sh` 按“初始拟合 → TS map → spatial → gtlike → 比较”分阶段组织；`steps_spectral.sh` 接着完成 100 MeV–500 GeV 谱分析。它们属于分析项目，仓库提供所调用的命令和模板。

## 项目开始前的检查清单

- [ ] 确认目标名称、J2000 坐标、观测时间、能量上下限和 ROI，核对下载数据覆盖所选范围。
- [ ] 准备 photon 事件文件及覆盖同一观测时间的 spacecraft 文件，或保存对应下载链接。
- [ ] 核对事件类别、事件类型、IRF 和配套的 Galactic、isotropic 背景。确认源表 XML 及其引用的延展源模板可读。
- [ ] 如果要叠加射电数据，准备带天球 WCS 的射电 FITS 或 DS9 contour，核对坐标系及视场覆盖。纯 LAT 分析可独立进行。

## 1. 下载与 prepare

将数据下载页的 URL 或 wget 文本保存为 `urls.txt`，最后一个参数为并行下载进程数：

```bash
fermiflow download ../rawdata/urls.txt ../rawdata 6
fermiflow init --mode project --config ../config/proj_1GeV.yaml
# 填写目标坐标、能段、原始数据及公共模型路径
fermiflow run --config ../config/proj_1GeV.yaml --mode prepare
```

`prepare` 建立事件筛选、GTI、ltcube、CMAP、CCUBE、binned exposure，以及 `shared/myTarget_model_16yr.xml` 和目录 region。2 GeV 与 100 MeV 分别使用各自项目配置和产品目录。[数据准备详情](docs/quickstart.md)

## 2. 参数策略与初始 gtlike

```bash
fermiflow init --mode model-policy --config ../config/model_policy.yaml
# 在策略中设置 spectral / norm / fixed、径向分区与背景归一化
fermiflow model --input-model ../shared/myTarget_model_16yr.xml --policy ../config/model_policy.yaml --output-model ../products_1GeV-500GeV/init_input.xml
fermiflow run --config ../config/proj_1GeV.yaml --mode like --input-model ../products_1GeV-500GeV/init_input.xml
```

`model` 打印修改前后自由参数总数；`like` 生成 source maps，依次运行 DRMNFB 与 MINUIT，输出 `init_minuit.xml` 和 `init_minuit_results.dat`。more/less 通过不同参数策略构建初始输入，复用对应能段的项目配置。[模型策略详情](docs/model-policy.md)

命令 `fermiflow model` 调用 [edit_model.py](fermiflow/edit_model.py)。从源码目录也可直接运行以下命令。输出 XML 可作为后续 gtlike 的输入。

```bash
python -m fermiflow.edit_model --input-model /path/to/myTarget_input.xml --policy /path/to/config/model_policy.yaml --output-model /path/to/myTarget_edited.xml
```

### gtlike 完成后的检查

- 核对 Galactic 弥散背景（如 `gll_iem_v07`）的归一化及误差。用 XML 的 `value × scale` 与模板标称值 1 比较。若明显偏离，检查弥散模板、ROI 与邻源模型，再判断偏离是否合理。
- 在最终 MINUIT 的 HESSE 段检查 `STATUS=NOT POSDEF`、`ERR MATRIX NOT POS-DEF` 或 `MATRIX FORCED POS-DEF`。结合最终协方差状态、EDM 和参数边界判断误差是否可靠。
- 对自由参数核查物理误差（XML 的 `error × |scale|`）与相对误差；固定参数的零误差应单独看待。若自由参数误差异常小，检查是否贴边、与邻源相关，并可用 profile likelihood 复核。
- 命令行 MINUIT 写出 `*_minuit.xml`。当 `pyLikelihood.sources` 中有模型内的源时，Python 用 `BinnedAnalysis` 和 `pyLikelihood.Minuit` 重新拟合，写出 `*_pyLikelihood.xml` 并打印逐源 TS 和通量。旧配置的 `summary.sources` 仍可读取。grid 比较使用命令行 MINUIT 的 likelihood。

项目自己的源名整理、添加候选源等步骤放在这一阶段。空间 grid 的基础 XML 包含本次拟合涉及的全部候选源。

## 3. TS map

```bash
fermiflow init --mode tsmap-grid --config ../config/tsmap_1GeV.yaml --target myTarget --energy-label 1GeV
# 设置 project_config、tasks、size 和 binsz
fermiflow tsmap-grid --config ../config/tsmap_1GeV.yaml --input-model ../products_1GeV-500GeV/init_minuit.xml
bash ../products_1GeV-500GeV/sbatch/submit_tsmap.sh
```

`tasks[].remove_sources` 选择从模型移除哪些源：空列表生成 `tsmap-res`，删源后生成 `tsmap-<源名>`。XML、FITS、sbatch 和 logs 默认放在输入 XML 所在目录及其子目录；FITS 在任务运行后产生。

**相同能段和数据设置下可共用一份 TS map YAML**，用 `--input-model` 选择不同组合。空间组合各有自己的目录，最终 TS map 因而随组合保存。提交脚本默认每次间隔 300 秒。[TS map 详情](docs/quickstart.md#批量-ts-map)

## 4. 空间模型组合

```bash
fermiflow init --mode spatial --config ../config/spatial_fit.yaml --target myTarget --energy-label 1GeV
fermiflow init --mode spatial-grid --config ../config/grid_1GeV.yaml --target myTarget --energy-label 1GeV
# 填写 base、sources、空间策略及任务输出位置
fermiflow spatial-grid --config ../config/grid_1GeV.yaml
bash ../products_1GeV-500GeV/spatial_grid/sbatch/submit_spatial.sh
```

模板将两阶段的提交脚本放在同一个 grid 的 `sbatch/`，日志放在 `logs/`。

组合 tag 按 YAML 源顺序命名，例如 `srcT-P-srcP-N-srcE-G`；P/G/D/N 分别为 Point/Gaussian/Disk/缺失。`include: [true, false]` 配合三种形态生成 P/G/D/N。受检源全部为 N 的组合直接进入后续 gtlike。

空间任务完成后：

```bash
fermiflow spatial-grid --config ../config/grid_1GeV.yaml --plot
fermiflow spatial-grid --config ../config/grid_1GeV.yaml --prepare-gtlike
bash ../products_1GeV-500GeV/spatial_grid/sbatch/submit_like.sh
```

文件衔接为：

```text
共同基础 XML
  → <tag>_spatial.xml + <tag>_spatial.yaml
  → <tag>/<tag>_spatial_final.xml + <tag>.reg
  → <tag>/<tag>_reloc_input.xml
  → <tag>/<tag>_reloc_minuit.xml
```

`_reloc_input.xml` 的谱参数和背景来自 `gtlike.template_model`（默认 `base.input_model`），受检源的位置、形态和尺度来自相应空间拟合结果。固定邻源只测试目标时，仅将目标列入 grid 的 `sources`，邻源保留在输入模板中。

`--plot` 输出 region 组合图以及各源 RA/Dec、延展半径比较图和 CSV。位置图默认显示绝对 RA/Dec，也可选择偏移模式。[空间分析详情](docs/spatial.md)

## 5. 比较空间模型与导出表格

gtlike 完成后：

```bash
fermiflow spatial-grid --config ../config/grid_1GeV.yaml --compare-likelihood --reference myTarget-P --csv ../products_1GeV-500GeV/spatial_grid/results.csv
python /path/to/fermiflow/scripts/csv_to_tex.py ../products_1GeV-500GeV/spatial_grid/results.csv ../products_1GeV-500GeV/spatial_grid/results.tex
```

`--reference` 填本轮 manifest 中的完整组合 tag。终端显示 likelihood、k、ΔTS、Δk 和 ΔAIC；CSV 还包含每个受检源的坐标、误差、r68、各阶段 TS 与备注。TeX 转换输出 AASTeX 表格数据行。

## 6. 100 MeV–500 GeV 谱型组合

准备该能段的数据产品后，采用选定空间模型的最终 `_reloc_minuit.xml`：

```bash
fermiflow init --mode spectral-grid --config ../config/spectral_100MeV.yaml
# base.project_config 指向 proj_100MeV.yaml；input_model 指向选定空间结果
fermiflow spectral-grid --config ../config/spectral_100MeV.yaml
bash ../products_100MeV-500GeV/spectral_grid/sbatch/submit_like.sh
# 拟合完成后
fermiflow spectral-grid --config ../config/spectral_100MeV.yaml --compare-likelihood --reference srcT-PL
```

一个源的 `[pl, lp]` 生成两组；两个源各测试两种谱型生成四组。全部空间参数固定，提交间隔为 3 秒。输出 `spectral_comparison.csv` 和逐源 PL/LP 对比的 `spectral_curvature.csv`。[谱型配置与输出](docs/sed.md)

## 7. 分能段 SED 与重拟合

启用 Python 汇总并有匹配的目标源时，程序在 `*_pyLikelihood.xml` 旁写入 `*_pyLikelihood_results.dat`。该文件保留普通源的命令行 TS，对指定点源和至少有一个自由参数的指定延展源重新计算 TS。其他延展源仅在缺少有效 TS 且最终 MINUIT XML 中存在 `free="1"` 时补算。全固定延展源仅保留已有的命令行 TS，跳过 Python TS 和上限扫描。银河及各向同性背景不参与扫描。逐源查看 `TS origin` 可确认来源。指定源另存通量和误差，能量通量单位为 MeV cm⁻² s⁻¹。原 MINUIT 文件保持不变。

新 SED 模板使用合并结果。旧配置需手动调整 `sed_filter.jobs[].results_file`。若只用已有 MINUIT 文件，仍可沿用原路径。要在每个能段测量两个源，请把两个 XML 源名同时列入 `pyLikelihood.sources` 和 `sed_filter.keep_normalization_sources`。

在项目 `scripts/` 下用一份 YAML 生成初次拟合和按 TS 筛选的重拟合任务。

```bash
fermiflow init --mode sed-grid --target myTarget --config ../config/sed_grid.yaml
# 对齐全能段参数、GTI、ltcube、sed_model 和 XML 源名
fermiflow sed-grid --config ../config/sed_grid.yaml
bash ../products_100MeV-500GeV/sed/sbatch/submit_initial.sh

# 等待拟合结束，核对 sed_filter.jobs 中的 XML/results 配对，只保留需要重跑的 bin
fermiflow sed-grid --config ../config/sed_grid.yaml --refit
bash ../products_100MeV-500GeV/sed/sbatch/submit_refit.sh
```

`--refit` 仅放开 TS 严格大于阈值的源、`keep_normalization_sources` 和弥散背景的归一化。如只需旧版低 TS 筛选，使用 `sed-grid --filter-only`。

直接重拟合单个能段可用 `run --mode bin-fit --input-model <修改后的_input.xml>`。`pyLikelihood.sources` 控制拟合结束时打印的源列表。[SED 详情](docs/sed.md#分能段-sed)

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [安装与更新](docs/installation.md) | 创建环境、本地安装与 GitHub 更新 |
| [数据准备与 TS map](docs/quickstart.md) | 数据、prepare、初始模型及残差图 |
| [模型参数策略](docs/model-policy.md) | 半径分区、谱参数、TS 筛选 |
| [空间模型](docs/spatial.md) | spatial-grid、固定邻源、绘图、CSV |
| [谱与 SED](docs/sed.md) | spectral-grid、分能段与筛选重拟合 |
| [注意事项与限制](docs/notes.md) | 路径、覆盖、任务衔接、失败结果与统计解释 |
| [排错](docs/troubleshooting.md) | 错误定位和结果追溯 |

### Spatial-grid AIC counts

Tested point sources count as 4 parameters; extended sources count as 5, except extended `srcE`/`extend`, which count as 6. Absent sources count as 0. Only tested source components contribute to k; common background parameters are omitted. This comparison assumes identical background freedoms across models; if they differ, these component-only AIC differences do not represent full-model AIC differences. Terminal and exports use delta AIC = 2 delta k - delta TS relative to the selected reference. Counts include parameters estimated in the preceding spatial stage. Review counts when parameters were fixed throughout both stages. Override per-source counts with:

```yaml
comparison:
  parameter_counts:
    srcT: {point: 4, gaussian: 5, disk: 5}
    srcE: {point: 4, gaussian: 6, disk: 6}
```
