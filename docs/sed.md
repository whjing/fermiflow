# 全能段谱拟合与 SED

## 单个源指定一种谱型

已有目标谱型的 XML 时，从项目的 `scripts/` 直接运行一次全能段拟合：

```bash
fermiflow run --config ../config/proj_100MeV.yaml --mode like --input-model ../shared/myTarget_PL_input.xml
```

若要从已有空间模型生成指定谱型，使用下节的完整 grid 配置，只在 `sources` 中保留目标，设为 `models: [pl]` 或 `models: [lp]`，并将 `comparison.reference` 设为对应的组合名（例如 `myTarget-PL`）。执行生成和提交命令后只运行一个组合。再用全能段拟合结果生成分能段 SED。

## 多源谱型组合测试（spectral-grid）

```bash
fermiflow init --mode spectral-grid --config ../config/spectral_100MeV.yaml
```

编辑配置：

```yaml
base:
  input_model: ../products_1GeV-500GeV/spatial_grid/srcT-P-srcP-P-srcE-G/srcT-P-srcP-P-srcE-G_reloc_minuit.xml
  project_config: ../config/proj_100MeV.yaml
  output_root: ../products_100MeV-500GeV/spectral_grid
  model_policy: ../config/model_policy_spectral.yaml
sources:
  - name: srcT
    models: [pl, lp]
  # - name: srcP
  #   models: [pl, lp]
slurm:
  working_dir: ../scripts
comparison:
  reference: srcT-PL
```

`sources` 每个源列出测试谱型：一个源两组、两个源四组、三个源八组；`models: [pl]` 表示该源只取一种谱型。支持 `pl (powerlaw)` 和 `lp(logparabola)`。

```bash
#生成批量提交任务的脚本
fermiflow spectral-grid --config ../config/spectral_100MeV.yaml
# 提交任务
bash ../products_100MeV-500GeV/spectral_grid/sbatch/submit_like.sh
# 任务完成后，比较likelihood
fermiflow spectral-grid --config ../config/spectral_100MeV.yaml --compare-likelihood --reference srcT-PL
```

多源时 reference 使用完整 tag，例如 `srcT-PL-srcP-PL`。命令行 reference 优先于 YAML；未指定时选最小 AIC。

生成以下文件
```text
spectral_grid/
├── spectral_grid_manifest.csv
├── spectral_comparison.csv       # 比较阶段生成
├── spectral_curvature.csv        # 有完成的PL/LP配对时生成
├── sbatch/submit_like.sh
├── logs/<tag>_like.log
└── <tag>/
    ├── <tag>_input.xml
    ├── <tag>_srcmaps.fits
    ├── <tag>_drmnfb.xml
    └── <tag>_minuit.xml
```

转换保持参考能量处的通量和局部斜率，LP的 beta 从0开始；Scale/Eb 和全部空间参数固定。未受检源沿用模板的谱参数和自由状态；`base.model_policy` 可统一调整自由参数。每个任务使用1 CPU、`fermi` 环境，提交间隔3秒。

PL 与 LP 的定义为：

$$
\frac{dN}{dE}=N_0(E/E_0)^{-\Gamma},
\qquad
\frac{dN}{dE}=N_0(E/E_b)^{-\alpha-\beta\ln(E/E_b)}.
$$

`spectral_comparison.csv` 包含 likelihood、k、ΔTS、Δk、ΔAIC、reference 和 notes。`--csv` 改变该表的输出路径。`spectral_curvature.csv` 在其他源谱型相同的条件下，逐源配对 PL 与 LP，输出 `ts_curve`、Δk和ΔAIC。

## 分能段 SED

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

### 手动运行单个能段

将选定全能段谱拟合结果复制为 `shared/myTarget_sed_input.xml`，在100MeV项目配置中设置：

```yaml
files:
  base_gti: "{products_dir}/{analysis_name}_gti.fits"
  sed_model: "{shared_dir}/myTarget_sed_input.xml"
pyLikelihood:
  sources: [srcT, srcP, srcE]
```

每个 bin 使用固定空间参数及全能段谱形，测量归一化。首次生成并拟合：

```bash
fermiflow run --config ../config/proj_100MeV.yaml --mode bin --nbins 6 --ibin 1
```

`ibin` 从1到6分别执行，输出按能段放在 `products_100MeV-500GeV/6bin01/ 至 products_100MeV-500GeV/6bin06/`。源摘要由 `pyLikelihood.sources` 控制，包含TS、photon flux、energy flux和谱参数。

## 仅筛选 XML

```bash
fermiflow sed-grid --config ../config/sed_grid.yaml --filter-only
```

该模式也可直接读取旧筛选 YAML。它只固定低于阈值的源，保留指定源归一化原有的自由状态，其他源参数不变，不生成作业。常规批量重拟合直接使用 `--refit`，无需先筛选。

仅筛选时生成 `*-tsltX_input.xml` 并打印自由参数修改前后数量。如需批量使用已生成的 XML，移除合并配置中的 `sed_filter` 段，在 `sed_grid.refits` 逐项填写 `ibin` 和 `input_model`，再运行 `sed-grid --refit`。单个 bin 也可直接运行：

```bash
fermiflow run --config ../config/proj_100MeV.yaml --mode bin-fit --nbins 6 --ibin 4 --input-model ../products_100MeV-500GeV/6bin04/myTarget_sed_6bin04-tslt2_input.xml
```

## 绘图辅助脚本

- `scripts/plot_sed.py`：日志数据点、上限、全能段曲线和近似误差带。
- `scripts/filter_sed_from_logs.py`：读取日志筛选低TS源的分析辅助脚本。
- `scripts/compare_likelihood.py`：指定模型数值，计算相对likelihood差异。

辅助脚本的输入、源名与输出路径在脚本中填写。SED 纵轴通常为 $E^2\,dN/dE$，单位 $\mathrm{erg\,cm^{-2}\,s^{-1}}$。
