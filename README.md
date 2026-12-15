# 股票分析家

多市场日线研究工作台。指标、筛选、回测、模拟盘和条件通知共用同一套 Python 实现：信号在收盘产生，成交在下一交易日开盘，费用和滑点进账本。

没有 `TUSHARE_TOKEN` 时使用可复现的本地研究样本，页面会标明「本地样本实算」，不会把它说成交易所实时行情。

## 运行

```bash
python3 -m pip install -r requirements.txt
python3 -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

浏览器打开 `http://127.0.0.1:8000`，用用户名和密码注册或登录。自选、通知、模拟盘和导入的模型按账号写在 `data/analyst.db`（可用 `ANALYST_DB` 换路径），重启后还在。密码只存摘要。行情样本每次按种子重算，不进库。回测和模拟盘可以导入 JSON 策略模型；页面上可以下载示例文件。模型只描述指标规则，不执行代码。

## 测试

```bash
python3 -m unittest tests.test_analyst
```
