# 新宇的日常工作 Skills

将 AppsFlyer 素材 CSV 填入飞书周/月模板，自动识别素材标签、标色、计算素材方向表现，并刷新 GP/iOS 历史优秀汇总。

仓库已包含飞书适配模块，不再依赖原作者电脑上的私有脚本。仅需 Python 3.9+、requests，以及使用者自己的飞书凭据和独立项目配置。

## 安装与首次配置

1. 下载仓库，将文件夹放到 `~/.codex/skills/af-feishu-weekly-game`，或在下载目录直接运行。
2. 运行 `python3 -m pip install -r requirements.txt`（Windows可使用 `python`）。
3. 复制 `profiles/new-project.example.json` 为本地项目配置，填写项目名、目标飞书、模板ID、GP/iOS考核线、汇总规则。`shared_workspace: "bundled"` 使用仓库自带模块。
4. 阅读 [首次项目问询](references/project-onboarding.md)，向使用者确认配置；离线预览和小样本验收后，将私有配置的 `validated` 设为 `true`。
5. 凭据仅设置在环境变量 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`；不要提交到仓库。

新项目不自动继承爱琳2标准。既有颜色规则可在 [识别与颜色说明](references/recognition-and-colors.md) 和 `assets/ailin2-quality-preset.json` 查看，明确选用后复制到自己的项目配置。真实飞书地址和原始业务数据不公开。

## 模板

- 已有飞书模板：配置 `template_sheet_id`，或 `template_source: "first_sheet"`。
- 没有模板：将 `assets/template.csv` 导入飞书，参考 `assets/template.schema.json` 的格式与下拉选项。它是通用重建模板，实际列宽以用户飞书模板为准。

## 执行

任务JSON示例（文件路径相对任务JSON所在目录）：

```json
{
  "game_prefix": "YOUR_PROJECT",
  "project_profile": "../profiles/your-project.json",
  "report_type": "monthly",
  "overwrite": true,
  "sheets": [{
    "title": "M11 GP(1101-1130)",
    "platform": "GP",
    "files": [{"path": "../inputs/gp.csv"}]
  }]
}
```

先在本地检查，不需要飞书凭据：

```sh
python3 scripts/run_weekly_game_report.py --config tasks/report.json --dry-run
```

确认后写入：

```sh
python3 scripts/run_weekly_game_report.py --config tasks/report.json
```

单独检查或刷新历史汇总（`--dry-run` 会读取飞书，但不写入）：

```sh
python3 scripts/refresh_historical_excellent.py --config tasks/report.json --dry-run
python3 scripts/refresh_historical_excellent.py --config tasks/report.json
```

每次配置为触发源的周/月更新后，主程序会调用仓库内汇总脚本，刷新双端汇总。失败会返回错误；已成功写入的源表不会被回滚。旧表保留为备份；失败的待核验表可人工检查后清理。

## 验证

```sh
python3 -m unittest discover -s tests -v
```

自动测试覆盖离线输入与模拟接口；真实飞书权限、复制模板后的样式和下拉展示，仍需使用者在自己的工作簿做小样本验收。项目首次接入后，日常只需提供CSV和周期。

## 混合项目导出与旧版分析

- CSV 默认保留所有行；仅丢弃数值为零的消耗和重复的广告系列+Ad。若同一导出含其他项目，先确认应纳入哪些项目，再写入同一周期表；不要靠项目名静默过滤。无渠道标识的行可在私有项目配置中设 `unknown_channel_label: "未标注"`，并将该标签加入渠道下拉选项。保留原广告系列，方便核对项目归属。
- 素材方向分析沿用旧周表：方向条数、花费、首日/3日/7日/30日ROI、总付费人数成本、CPI、优质命中、综合分与建议；其下为花费 Top10、ROI 趋势和建议动作占比。花费、收入及成本显示美元，ROI 显示百分比。源表未提供总付费人数时不以首日付费人数替代。
- 历史周表的 ROI 汇总使用全部已记录消耗作为分母；新鲜素材缺少 D3/D7 数据会压低该口径。分析时结合数据成熟度判断，不要将缺失当成已实现的零回收。
