# 股票分析家

多市场日线研究工作台。指标、筛选、回测、模拟盘和条件通知共用同一套 Python 实现：信号在收盘产生，成交在下一交易日开盘，费用和滑点进账本。

生产环境用腾讯日线和东方财富基金净值拉真实行情；有 `TUSHARE_TOKEN` 时可再刷新 Tushare 日线和复权因子。本地研究样本只给单元测试（`ANALYST_FEED=sample`），页面不展示生成行情、示意新闻或预置模拟盘实例。页面会标明来源，不会把日线说成盘中实时。新建模拟盘可选模型、初始资金、标的范围和交易成本；运行中的实例由后台每分钟检查并自动推进到最新交易日。

## 运行

```bash
python3 -m pip install -r requirements.txt
python3 -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

浏览器打开 `http://127.0.0.1:8000`，用用户名和密码注册或登录。自选、通知、模拟盘和导入的模型按账号写在 `data/analyst.db`（可用 `ANALYST_DB` 换路径），重启后还在。密码只存摘要。真实行情写入缓存；单元测试里的研究样本按种子重算，不进库。回测和模拟盘可以导入 JSON 策略模型；页面上可以下载示例文件。模型只描述指标规则，不执行代码。

首个量化模型来自私有仓库 [ligymail/quant](https://github.com/ligymail/quant) 的最终盈利方案（Top10 ≤10 元、持有 20 日、无止损止盈、MA5 过滤）。回测页 / 模拟盘页点「加载 quant 模型」，或 `POST /api/models/quant`。仓库若未附带 LightGBM 权重，工作台跑规则层近似（不执行 quant 代码）；可用 `QUANT_ROOT` 指向本地 clone。

## 测试

```bash
python3 -m unittest tests.test_analyst
```
