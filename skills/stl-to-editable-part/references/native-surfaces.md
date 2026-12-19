# 抽壳、交汇圆角、双截面放样和斜孔

先从原件确认目标形状、单位、坐标系和真实折边。3MF 先按组件实例和变换提取单件 STL。以下命令在技能目录运行，示例采用毫米。为每件使用独立目录。选择与实测形状一致的方法，拟合或验收失败时保留原几何逐区处理，禁止通过删孔、削掉细节或随意放宽公差使其通过。

## 直接从 STL 生成原生件

若整件符合以下三种外形之一，先核对原件和单位，再执行一条命令。

```powershell
& '.\scripts\run-on-windows.ps1' -Source '.\source.stl' -Destination '.\work\part.SLDPRT' -WorkDir '.\work' -Units mm -FitEnvelope auto
```

Python 等效选项为 `--fit-envelope auto`。程序依次尝试等厚开口盒、十二边等半径圆角盒体和双截面三次样条放样。只有一种方法能解释整件时才继续建立光滑基线、双向采样、建模和验收。没有合适方法时保留原几何并报告原因，多个方法都匹配时核对设计意图再指定类型。斜孔另走下文的 CSG 流程。

手动检查拟合时用 `plan_envelope.py`，指定 `--family auto` 或下列某一类型。工作目录中保留 `result.json`、`result.step` 和 `plan.json`。按需设置采样参数后再用 `--plan` 建模。

## 等厚开口盒

```text
python scripts/plan_envelope.py source.stl work/fit --family rounded_shell --units mm
```

支持沿 X、Y、Z 的正负方向开口、底面平直、四个侧面相互垂直或平行的等厚壳体。四条立边可分别为直角或固定半径圆角。圆角外半径须大于壁厚，直边间须保留可辨识的平面段。

1. 分别提取底面、内腔底面和开口边沿，要求轮廓环数依次为 1、1、2。对照四侧和底板五处厚度，检查每个内外圆角的同心关系、端部退距与圆弧覆盖。每个侧壁三角面必须落在对应平面段或圆柱段上。
2. 按开口轴选取另外两轴，依次为 X 对 YZ、Y 对 ZX、Z 对 XY。`corner_radii_mm` 依次对应两轴的最小最小、最小最大、最大最小和最大最大四个角，0 表示保留直角。拟合容差内相同的半径共享一个圆角特征。若原件意图要求独立控制，请分开设置。
3. SolidWorks 创建拉伸、按半径分组的 `Wall_Round…` 圆角和 `Wall` 向内抽壳。每次圆角后重新按端点和长度选边。单独试改厚度及每组半径，核对外形包围盒、11 个平面位置、内外圆柱中心与半径，再恢复。直壁与圆弧之间检查相切，底边和口沿保留折角。
4. 不适用于带挂钩、密集竖纹、侧孔、底孔、倒扣、斜壁、额外台阶、底部过渡圆角或不同底厚的容器。不得用自动抽壳覆盖这些几何。

v0.6.0 在 SolidWorks 2025 SP5 的实测使用四个合成样件。各件只有一张完全定义草图，修改各项驱动尺寸后均可恢复。

| 样件 | 开口 | 壁厚 (mm) | 整件唯一尺寸 | 重开导出与网格双向最大采样偏差 (mm) |
| --- | --- | ---: | ---: | ---: |
| 两对角分别为 R3 和 R2 | +Z | 1 | 6 | 0.002098 |
| 两个直角、一个 R3、一个 R2 | −X | 1 | 6 | 0.002098 |
| 四角 R2.5，原点偏置 | +Y | 0.8 | 7 | 0.001749 以内 |
| 四个直角 | +Z | 1 | 4 | 小于 0.000001 |

## 交汇圆角

适用整件为轴对齐长方体、十二条棱具有同一半径、每个角点三条圆角相交的情况。要求六个平面均有剩余面积。检查真实折边，排除设计意图为多面倒角的零件。

```text
python scripts/plan_envelope.py source.stl work/fit --family rounded_box --units mm
```

从六个平面测量 24 个退距，核对全部顶点以及十二片圆柱和八片球面的内部支持。STEP 回读检查面型和半径，在 48 条非退化连接边上各取 5 个点，核对两侧切平面夹角不超过 0.01°。原生计划用长方体拉伸和一个 `box_fillet`，按端点、方向和边长范围选择全部十二条直边。保存重开后核对 `Fillet`、十二个圆柱面及八个球面，单独试改并恢复半径。

不支持局部选边、不同半径相交、变半径、一般滚动球过渡，或带额外孔槽的圆角盒体。

## 双截面三次样条放样

适用两个平行 Z 端面、两侧 X 定值、底部 Y 定值的实心件。上表面可在两个端面分别写成三次多项式 `y(x)`，对应位置之间沿 Z 线性插值。两条截面允许不同。每个端面至少需要六个不同的曲线上内部横坐标，并检查采样覆盖。

```text
python scripts/plan_envelope.py source.stl work/fit --family spline_loft --units mm
```

仅用端面边界拟合四个控制点的三次 Bézier 曲线。根据两端截面核对整件三角面，包括中间的截面。中段鼓包、扭转或额外特征无法由此模型解释时停止。原生计划 `spline_loft` 在两个草图内各创建一条三次 B 样条和三条直线，形成封闭轮廓并建立 `Blend` 放样凸台。重开后检查两个草图仍各有一条样条。检查预期的尺寸是否能改变目标部位，未验证每个控制点可独立驱动。

任意 NURBS 曲面网、含导引线的放样和有倒扣的截面仍需逐区建模。

## 从拟合结果构建原生零件

单独拟合时 `work/fit` 须尚未创建。默认顶点拟合容差为 0.0001 mm，双向最大采样偏差限制为 0.05 mm，采样间距 3 mm，每个方向预算 150000 点。按原网格精度和需求设置 `--fit-tolerance-mm`、`--max-deviation-mm`、`--sample-spacing-mm` 和 `--max-samples`。检查顶点、边中点、三角面内部及每张 CAD 面的内部。预算用尽则停止。

```text
python scripts/convert_part.py source.stl work/native.SLDPRT --units mm --work-dir work/job --plan work/fit/plan.json --verified-geometry-step work/fit/result.step --verified-geometry-report work/fit/result.json
```

## 斜孔

按 [CSG 分析及区域解释](csg-native.md#分析与区域解释) 获取 `smooth.json` 与 `smooth.step`。外形必须是轴对齐盒体。依据圆柱孔壁轴线、外部开口和真实平底区分斜盲孔和斜通孔。独立确认各个孔的方向。无外部开口的斜孔段、锥底和倒扣需单独处理。

```text
python scripts/plan_from_regions.py smooth.json --baseline smooth.step --plan-out work/plan.json --evidence-out work/plan-evidence.json
python scripts/convert_part.py source.stl work/native.SLDPRT --units mm --work-dir work/job --plan work/plan.json --verified-geometry-step smooth.step --verified-geometry-report smooth.json
```

`oblique_cut` 从毛坯外的 `start_mm` 沿单位向量 `normal` 切削。盲孔的 `start_mm + normal × length_mm` 是实测孔底中心。`length_mm` 包含毛坯外的空行程，不能作为图纸孔深。通孔使用贯穿终止。执行器创建定位线草图、倾斜基准面、圆草图和拉伸切除，由实体求交形成孔口。重开检查切除类型 `ICE`、基准面父特征、轴线位置、方向及半径。

若通用审核工具报告 `_Hinge` 草图未被使用，在日志核对 `Datum ... parents=` 包含相应草图，确认引用有效、完全定义、无固定约束、试改后可恢复。不得直接忽略警告。基准面角度可能同时显示在孔草图内，按尺寸归属去重，保留整件统计。

## 验收证据

上述四种计划都要求 STL 和 STEP 哈希对应通过双向采样的光滑基线，斜孔另核对区域分析。整件或单张草图超过 100 个唯一尺寸仍要按[数量审核](native-reconstruction-performance.md#密集尺寸数量审核)复核。v0.6.0 的 `convert_part.py` 自动从保存重开后的原生件生成 `native-export.step`，按基线的间距、弦差、采样预算和偏差限制重新对照原始网格。查阅 `native-export.json`，并按原件复核关键截面。

以下为 v0.5.0 在 SolidWorks 2025 SP5 实测的四个合成样件。每件均为单一实体，试改驱动尺寸后形体发生变化，恢复后与导入基线的两个方向实体差均为 0 mm³。

| 合成样件 | 原生特征 | 完全定义草图数 | 整件唯一尺寸 | 网格到重开导出 STEP 最大采样偏差 (mm) | 反向 (mm) |
| --- | --- | ---: | ---: | ---: | ---: |
| 10 × 8 × 6 mm，R1 | Fillet | 1 | 4 | 0.008660 | 0.008663 |
| 不同三次截面，间距 5 mm | Blend | 2 | 7 | 0.004014 | 0.004154 |
| Ø2 斜盲孔 | ICE | 3 | 9 | 0.000536 | 0.000699 |
| Ø2 双向倾斜通孔 | ICE | 3 | 9 | 0.000510 | 0.000482 |

导出复测使用 3 mm 采样间距、每方向 160000 点预算、0.007 mm CAD 辅助三角化弦差。圆角半径 1 → 0.95 → 1 mm，试改前后实体差约 1.818 mm³。重开导出件 240 个连接样点的最大切平面夹角约 0.00000085°。采样结果只描述这些样件和取样位置，无法给出全表面严格误差上界。
