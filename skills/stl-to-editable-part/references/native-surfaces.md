# 交汇圆角、双截面放样和斜孔

先从原件确认目标形状、单位、坐标系和真实折边。3MF 先按组件实例和变换提取单件 STL。以下命令在技能目录运行，示例采用毫米。为每件使用独立目录。选择与实测形状一致的方法，拟合或验收失败时保留原几何逐区处理，禁止通过删孔、削掉细节或随意放宽公差使其通过。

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

上述两条命令任选一条，`work/fit` 须尚未创建。默认顶点拟合容差为 0.0001 mm，双向最大采样偏差限制为 0.05 mm，采样间距 3 mm，每个方向预算 150000 点。按原网格精度和需求设置 `--fit-tolerance-mm`、`--max-deviation-mm`、`--sample-spacing-mm` 和 `--max-samples`。检查顶点、边中点、三角面内部及每张 CAD 面的内部。预算用尽则停止。成功后同一目录生成 `result.step`、`result.json` 和 `plan.json`。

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

上述三种新计划都要求 STL 和 STEP 哈希对应通过双向采样的光滑基线，斜孔另核对区域分析。整件或单张草图超过 100 个唯一尺寸仍要按[数量审核](native-reconstruction-performance.md#密集尺寸数量审核)复核。执行[保存重开及几何比对](workflow.md)后，复杂曲面还要将最终零件导出 STEP，与原网格双向采样，检查连接及关键截面。

以下为 v0.5.0 在 SolidWorks 2025 SP5 实测的四个合成样件。每件均为单一实体，试改驱动尺寸后形体发生变化，恢复后与导入基线的两个方向实体差均为 0 mm³。

| 合成样件 | 原生特征 | 完全定义草图数 | 整件唯一尺寸 | 网格到重开导出 STEP 最大采样偏差 (mm) | 反向 (mm) |
| --- | --- | ---: | ---: | ---: | ---: |
| 10 × 8 × 6 mm，R1 | Fillet | 1 | 4 | 0.008660 | 0.008663 |
| 不同三次截面，间距 5 mm | Blend | 2 | 7 | 0.004014 | 0.004154 |
| Ø2 斜盲孔 | ICE | 3 | 9 | 0.000536 | 0.000699 |
| Ø2 双向倾斜通孔 | ICE | 3 | 9 | 0.000510 | 0.000482 |

导出复测使用 3 mm 采样间距、每方向 160000 点预算、0.007 mm CAD 辅助三角化弦差。圆角半径 1 → 0.95 → 1 mm，试改前后实体差约 1.818 mm³。重开导出件 240 个连接样点的最大切平面夹角约 0.00000085°。采样结果只描述这些样件和取样位置，无法给出全表面严格误差上界。
