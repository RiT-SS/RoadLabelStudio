# RoadLabel Studio · 路见

道路巡检视频标注工作台。沿时间轴找到病害出现的片段，逐帧核对边界，把同一段里的标签一次写入，再导出复核结果。

[视频库](#视频库)　 /　 [区间复核](#区间复核)　 /　 [本地运行](#本地运行)　 /　 [部署指南](docs/deployment.md)　 /　 [道路样例](docs/real-examples.md)

![工作台选中纵向裂缝的 34 帧区间，右侧显示七类病害评分与复核备注](docs/images/screenshots/workbench-current.png)

**纵向裂缝复核示例**　播放头停在第 110 帧。点击「确认此帧」只保存这一帧，点击「确认选区」则将标签写入第 90 至 123 帧，共 34 帧。

## 视频库

![训练库中的四个道路样例，展示批量操作、初标状态和人工复核进度](docs/images/screenshots/library-current.png)

| 工作区 | 初标方式 | 复核与交付 |
| --- | --- | --- |
| **训练库** | 人工标注，或让视觉模型按采样帧、逐帧给出分类分数 | 修正标签和区间，保留初标依据与人工修改历史 |
| **生产库** | DTQ 级联推理提出候选区间 | 人工检查、补标，按需导出已确认帧或完整记录 |

按名称、状态筛选视频后，可以沿当前顺序连续复核。再次打开同一部视频，浏览器会恢复上次停留的帧号和播放模式。服务器保存已提交的标注。

## 区间复核

1. **定位**　用 `←` 和 `→` 逐帧查看。对已生成去隔行副本的视频，可在同一帧切换原片与处理版。
2. **划段**　按 `I` 标记起点，按 `O` 标记终点。拖动选区边缘微调范围，遇到遮挡时可拆开处理。
3. **确认**　七类病害独立评分，一帧可以有多个标签。看不清的画面标为「难判」，计入复核进度，导出已确认帧时自动排除。
4. **查漏**　按 `U` 跳到最早的标注缺口。用完整性检查核对待处理区间，再导出 JSON 或 CSV。

<details>
<summary><strong>标注类别与统计口径</strong></summary>

七类病害包括纵向裂缝、横向裂缝、块状裂缝、松散、坑槽、波浪拥包和修补。正常和难判分别记录。

- **标注覆盖率**按待复核、已确认和难判已核的帧数之和除以原片总帧数计算。
- **人工复核率**只计已确认和难判已核的帧。人工修改优先于当前初标版本。
- **病害分布**按已确认帧统计，单类分值达到 0.5 即计入该类。多标签帧在病害总数中只计一次。

</details>

## 本地运行

需要 Python 3.11 或更新版本，以及可从命令行调用的 FFmpeg 和 ffprobe。在仓库根目录执行以下命令即可启动本机工作台。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python run.py --port 8780
```

打开 [本机工作台](http://127.0.0.1:8780/)。人工标注可以直接使用 CPU。默认数据目录为 `data/`，可通过 `STUDIO_DATA_DIR` 指定其他位置。

<details>
<summary><strong>模型接入与工程结构</strong></summary>

| 模块 | 实现 |
| --- | --- |
| [浏览器工作台](static/app.js) | 原生 JavaScript，视频播放、帧定位与时间轴编辑 |
| [服务端](studio/app.py) | FastAPI 提供视频、任务、复核及导出接口 |
| [区间编辑](studio/timeline.py) | SQLite 记录区间变更、版本冲突与撤销历史 |
| [初标队列](studio/worker.py) | 调用视觉模型，保留已完成帧，支持中断续跑 |
| [模型调度](studio/model_runtime.py) | 按可用显存并行调度任务，空闲时释放实例 |
| [生产库接入](studio/cascade.py) | 调用独立的 RoadDamageTemporal 运行环境 |

训练库可接入本地 Qwen2.5-VL 或兼容的视觉 API。生产库使用 `STUDIO_DTQ_ROOT` 定位 RoadDamageTemporal，默认读取同级目录。运行级联初标需另备该项目的 Python 环境、`configs/dtq_inference_v1.json` 和模型权重。

[部署与模型配置](docs/deployment.md) · [配置示例](.env.example) · [测试用例](tests/)

</details>

<details>
<summary><strong>项目记录与早期界面</strong></summary>

- **2026 年 12 月**　加入双视频库、区间编辑、连续复核与分库统计。
- **2026 年 10 月**　加入按显存余量并行调度标注任务的支持。

[早期工作台](docs/images/screenshots/annotation-workbench.png) · [候选筛选](docs/images/screenshots/candidate-filtering.png) · [任务队列](docs/images/screenshots/task-queue.png) · [演示环境](docs/demo.md)

</details>

---

本仓库公开合作项目的部分源码。团队运行实例仅供内网使用。

截图由当前前端载入公开道路图片和预设演示数据生成。时间轴、分数和进度仅演示交互。图片来自 *Cracks and Potholes in Road Images* 与 *RoadSens-4M*，采用 CC BY 4.0 许可。[作者、原图与裁切说明](docs/images/real/ATTRIBUTION.md)
