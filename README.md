# common-stock

一个可运行的多市场选股效果验证骨架。核心、本地 CSV 与公开 A 股 Drive 数据链只使用 Python 标准库；AKShare 仅作为可选的代码名称补全依赖。它只覆盖以下闭环：

`规范化行情 -> 参数化因子 -> 过滤/排名 -> 候选标的 -> 未来 N 个交易时段收益 -> 汇总统计`

它刻意不包含订单、成交、持仓或资金曲线模拟。

项目范围、兼容语义、当前进度和后续任务见 [SPEC.md](SPEC.md)。

## 打开研究工作台

页面启动时会自动创建或迁移 SQLite 模式，包括 `instruments`、Drive 专用账本以及统一的 `data_import_runs` / `data_import_files` 导入记录。账本表若被意外删除，下次启动也会检查并重建，不需要手工执行 SQL：

```bash
PYTHONPATH=src python3 -m common_stock.cli web --market CN_A --port 8000
```

浏览器打开 [http://127.0.0.1:8000](http://127.0.0.1:8000) 即进入统一工作台，不需要记忆子页面地址。每个实例只服务启动时指定的一个市场，页面不提供市场切换；端口只负责网络监听，不参与市场判断。所有页面共享固定导航：工作台、标的目录、股票池、策略、因子库和行情。数据同步只在工作台操作，不再占用独立导航、工作流入口或标的目录空间。工作台通过只读 `/api/workspace-summary` 展示真实的当前市场、标的数、手动池数、最新 qfq 行情日期与同步状态；原来的跨页面快捷入口已由真实的每日选股结果替代。标的目录仍兼容 `/instruments`，股票池为 `/pools`，行情为 `/market`；原有 API 不变。

工作台的“每日选股结果”只读取 `strategy_runs.run_kind='formal'` 及其 `strategy_run_candidates.selected=1` 明细，不把测试选股或回跑记录混入。`GET /api/daily-selections` 先按策略确定最近 30 个正式结果日，再提供选中日期的股票、排名、得分、收盘涨跌与因子值；同日重复运行时读取最新一次。页面按“策略 → 日期卡片 → 明细”切换，主区固定展示前 10 只和总数，超过 10 只可打开弹窗分批读取完整清单。现有 `strategy_runs` / `strategy_run_candidates` 已经是正式每日结果的权威表，不重复创建 stock 旧项目的 `daily_screen_result`。

SQLite schema 只在服务启动或显式初始化时检查；同一 Catalog 实例的运行期读取不再重复执行 `BEGIN IMMEDIATE`。正式数据库使用 WAL，使同步写入期间的工作台、策略和行情 SELECT 可以读取一致快照；SQLite 仍只允许一个 writer。工作台标的数直接使用 `COUNT(*)`，根页面只请求一次摘要，避免为了一个数字加载完整目录或重复扫描最新日期。

### A 股日线 K 线页面

在标的池点击任一代码，或直接打开 `http://127.0.0.1:8000/market?symbol=600519.SH`。页面只服务当前 CN_A 实例；顶部输入代码片段或中文名称会调用轻量只读接口 `GET /api/instrument-suggestions`，以下拉候选完成标的选择，也支持方向键与 Enter。行情页继续负责 3 月/1 年/3 年/全部范围、前复权 OHLC 蜡烛图、底部成交指标、价格与成交区共享十字准线，以及鼠标或左右方向键的单日读数；标的目录仍负责批量浏览和基础信息检索，两者不再要求用户重复进行精确代码匹配。触控板上下滑会围绕指针灵敏缩放（最少 12 根、最多 12000 根可见 K 线），左右滑只平移时间窗口；Shift+滚轮也可平移，鼠标拖拽保持可用。一次触控板惯性手势会锁定为缩放或平移。向左接近已加载边界时，页面通过同一只读行情 API 按需取得更早 500 个交易日，按日期合并去重并保持当前画面；请求单飞，最多缓存 12000 个交易日，到达最早历史后停止请求并显示提示。双击图表、“重置视图”按钮或键盘 `0` 恢复最初选择的 3 月/1 年/3 年/全部范围，键盘 `+/-` 也可缩放。

行情口径由市场配置返回的 `display_spec` 驱动，而不是由通用图表假定 `volume` 的含义。配置用 `default_lower_metric_key` 选择底部主指标，并用 `scale` 声明展示换算。当前 CN_A 底部默认显示原始成交额（`amount / 100,000,000`，单位亿元），原始成交量（股）保留在十字线单日读数中；US 显式预留原始成交量为默认指标，CRYPTO 显式预留 quote turnover 为默认指标，但本轮没有接入后两者的真实数据。

图表使用新的只读分页接口 `GET /api/market-data/daily`。参数仅允许 `symbol/start/end/limit/offset/order`，其中 `order` 严格限制为 `asc` 或 `desc`，供历史边界读取；完整 A 股代码必须带 `.SH/.SZ/.BJ`。每页默认 1000、最大 2000 条，offset 最大 200000。响应包含排序、总数、是否还有下一页、行情口径和当前页 bars。原 `/api/daily` 保持兼容。

默认数据库按市场隔离在当前 macOS 用户的 Application Support 目录：`common-stock-cn-a.sqlite`、`common-stock-us.sqlite`、`common-stock-crypto.sqlite`。运行数据不会写入 Git 项目目录，也不依赖当前工作目录；临时使用其他数据库时仍可传入 `--db /path/to/catalog.sqlite`。

同时启动 A 股与美股实例：

```bash
PYTHONPATH=src python3 -m common_stock.cli web --market CN_A --port 8000
PYTHONPATH=src python3 -m common_stock.cli web --market US --port 8001
```

需要手工准备少量样例时，可先运行：

```bash
PYTHONPATH=src python3 -m common_stock.cli instruments add \
  --runtime-market CN_A \
  --market CN_A --symbol 600519.SH --name 贵州茅台 --currency CNY --source manual

PYTHONPATH=src python3 -m common_stock.cli instruments add \
  --runtime-market US \
  --market US --symbol ACME --name 'Acme Corp' --currency USD
```

## 运行

需要 Python 3.11+。推荐为每次部署创建独立虚拟环境；A 股代码名称后台补全还需要安装可选的 AKShare 依赖：

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e ".[akshare]"
```

在项目根目录执行测试：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m common_stock.example
```

普通测试不访问真实账号，也不会意外启动大文件同步。需要验收公开数据源时，显式运行匿名只读集成测试；它只读取并校验 `latest.json`，不会下载 full/update ZIP，也不需要 Google OAuth：

```bash
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
    -u http_proxy -u https_proxy -u all_proxy \
    COMMON_STOCK_RUN_LIVE_DRIVE_TESTS=1 PYTHONPATH=src \
    python3 -m unittest discover -s tests -p 'test_google_drive_live.py' -v
```

直接使用仓库内的跨市场 CSV 样例：

```bash
PYTHONPATH=src python3 -m common_stock.cli import examples/sample_ohlcv.csv

PYTHONPATH=src python3 -m common_stock.cli view examples/sample_ohlcv.csv \
  --market XNYS --symbol ACME --currency USD \
  --start 2026-02-02T00:00:00Z --end 2026-02-04T00:00:00Z

PYTHONPATH=src python3 -m common_stock.cli run examples/sample_ohlcv.csv \
  --as-of 2026-01-30T21:00:00Z \
  --future-periods 2 --top-n 2 \
  --filter-mode percentile_rank --filter-min 0
```

三个命令都读取并严格校验 CSV，再在内存中创建快照；`import` 当前用于验证和查看摘要，不会写数据库。`view` 的起止时刻均为含端点区间。`run` 使用已有量比策略和验证链路，并输出格式化 JSON。可用参数见 `python3 -m common_stock.cli <命令> --help`。

也可以安装为可编辑包后运行命令：

```bash
python -m pip install -e .
common-stock import examples/sample_ohlcv.csv
common-stock-demo
```

示例使用上交所和纽交所两个合成标的，输出稳定的 JSON 运行产物，其中包括输入快照摘要、候选、逐标的未来收益和统计结果。

## SQLite 标的目录

项目不维护、读取或生成 YAML 标的清单。需要持久化的标的身份与元数据只以每市场独立 SQLite 数据库中的 `instruments` 表为权威来源。目录管理命令使用 `--runtime-market CN_A|US|CRYPTO` 选择对应默认数据库，也可用 `--db` 显式覆盖。

初始化数据库并管理标的：

```bash
PYTHONPATH=src python3 -m common_stock.cli instruments init \
  --runtime-market US

PYTHONPATH=src python3 -m common_stock.cli instruments add \
  --runtime-market US \
  --market US --symbol ACME --name 'Acme Corp' --currency USD

PYTHONPATH=src python3 -m common_stock.cli instruments list \
  --runtime-market US --market US
```

`delete` 是永久操作，必须额外提供 `--yes`。数据库父目录必须已经存在，数据库文件本身会自动创建。项目已忽略常见 `.sqlite/.sqlite3` 运行时文件，避免误提交本地目录数据。

`instruments` 保存 `market`、`symbol`、`name`、`currency`、`source`、`created_at`、`updated_at` 与两项最新市值，并由数据库自身强制 `UNIQUE(market, symbol)`。目录只负责身份与元数据，不含启用状态；DataSource 决定数据同步范围，未来策略股票池另行决定策略运行范围。时间为带时区的 UTC ISO 8601；应用边界与 SQL `CHECK` 同时约束规范标识、币种和来源。`PRAGMA user_version` 负责版本化初始化与迁移，遇到比当前程序更新的模式会停止，而不是猜测兼容。

项目根目录 `seeds/` 仅保存代码列表。服务启动时只读取当前市场对应的 `cn_a.txt`、`us.txt` 或 `crypto.txt`，只补充数据库中缺失的标的，不删除也不覆盖已有记录。新记录显示“基础信息待补全”：A 股可由 AKShare 补全；美股与加密资产适配器暂未配置。seed 不保存行情，也不表达启用状态，历史行情同步仍需单独执行。

`CN_A` 页面启动后会立即开放 HTTP，再由单个后台任务调用 AKShare `stock_info_a_code_name()` 一次获取 A 股代码与简称，并在内存中按六位代码及 `.SH/.SZ` 规则匹配全部待补全 seed。成功时写入名称并把来源更新为 `akshare`；缺少可选 SDK、超时、网络或供应商数据错误只在页面/API 显示安全摘要，记录保持待补全并在下次启动重试。US/CRYPTO 当前不启动补全任务。

## 手动股票池

从标的目录右上角进入“手动股票池”，或直接打开 `http://127.0.0.1:8000/pools`。页面只显示当前服务实例的市场，不提供市场切换。可以创建带可选说明的股票池、查看成员数、选择一个池后按代码或名称搜索当前目录，并逐个添加或移除成员；删除股票池只级联删除其成员关系，不删除标的或行情。

对应 API 为 `GET/POST /api/manual-pools`、`GET/POST /api/manual-pools/{id}/members`、`DELETE /api/manual-pools/{id}/members/{symbol}` 与 `DELETE /api/manual-pools/{id}`。客户端不能传入 market，池、搜索标的和成员操作都由当前实例市场约束；重复成员、重复池名和跨市场标的会明确拒绝。当前池类型只有手动池，不实现条件池、AI 筛选或批量编辑。稳定的 pool id、instrument id 成员关系和时间戳供策略配置与运行结果引用。

## 因子与选股策略

打开 `http://127.0.0.1:8000/factors` 查看因子库。列表只突出研究者最常用的三部分：中文“逻辑”、带中文名称和解释的“参数”、以及包含意义、单位和示例的“输出”；每个真实因子都有“查看详情”。详情路由为 `/factors/{factor_id}/{version}`，对应严格 API 为 `GET /api/factors/{factor_id}/{version}`；详情仍以这三部分为主，版本、输入字段、频率、lookback、可用时点和支持市场收在默认折叠的“技术口径”中。`logic_template`、`output_description`、`output_example` 和参数中文元数据都来自统一因子注册表，页面不按 factor id 猜文案；API 不接受查询参数或客户端 market。

当前 CN_A 内置成交额量比、成交量量比、跳空涨跌幅、日内涨跌幅、价格区间位置、日内 K 线位置和平均总市值。量比输出单位是倍数 `ratio`，不是百分比：`1.50` 表示当日量额为窗口平均值的 `1.5` 倍，不是 `150%`；涨跌幅与位置输出为小数比例。缺少完整窗口或必要源字段时因子无输出，不用零值静默填充。

因子页的“新增因子”可直接编写可信 Python 代码。代码必须定义 `lookback(params)` 和 `compute(bars, params)`；测试按钮用当前 SQLite 的真实标的、交易日和参数执行，但不保存。发布后写入 `python_factor_definitions`，自动生成不可变的新版本，并立即进入当前进程的策略编辑与运行链路，不需要重启。已发布版本不能覆盖，修改时从详情页创建下一版本。`POST /api/factors/test` 只测试，`POST /api/factors` 才发布。

这是单用户本地研究工具的可信代码执行：Python 与 Web 服务运行在同一进程，因子代码拥有该服务进程的 Python 权限，不提供沙箱，也不能给不受信任用户开放写接口。数据库因子属于 SQLite 数据，不会随 Git 代码迁移；换机器时应备份或复制数据库。服务启动会自动迁移到 schema v19，并在缺失时创建因子表。

打开 `http://127.0.0.1:8000/strategies`。内置因子与 SQLite Python 因子都按稳定 `factor_id + version` 注册，声明类型参数、lookback、输出单位、字段口径和可用时间；策略 JSON 只保存因子引用与具名参数，同次运行对相同引用去重。不创建按策略复制的因子实例，不支持表达式 DSL 或 AI 因子；未知因子会在保存或运行前明确拒绝。无因子策略仍是合法基线。页面只提供一个“筛选数量”输入：填写正整数表示最多保留前 N 只，留空表示保留全部匹配标的；存储层继续使用兼容的 `fixed_count` / `all_matches` 契约。

策略必须关联当前市场的手动股票池。过滤支持 `raw/percentile/rank` 与 `> >= < <= == !=`，所有过滤条件的 percentile/rank 都在过滤前的初始有效截面独立计算，并以 AND 组合；通过后在通过集合重新计算加权排名，固定 Top N。过滤并列采用平均名次（与 stock 默认行为一致），评分并列采用最小名次（与 stock 一致），最终同分再按 symbol 升序，确保结果稳定。指定决策日必须有当日 qfq bar，查询严格使用 `trade_date <= decision_date`；成交额因子读取分析表中明确复制的 `raw_CNY` amount。

“测试选股”用于检查单个决策日，可临时覆盖筛选数量，不修改策略定义；测试记录仍可保存为 `test` 运行。“回跑”取代原先分开的“正式运行 / 效果验证”：用户选择开始与结束日期，系统在区间内具备完整未来数据的交易日逐日运行已保存策略，并一次统计多个未来交易日周期。回跑可选择是否保存，默认不保存；不保存时结果仅在当前页面查看，保存时才写入现有验证结果表。单次最多 500 个有效交易日，避免一次请求长期占用本地研究服务。

回跑兼容旧 `stock` 的多周期读法：每个选股日只执行一次策略，再为同一批候选分别读取每只股票自身在选股日之后第 N 根可用 qfq 日线。结果顶部先显示选股总次数，再按周期显示 X 日胜率、X 日平均收益率和有效样本数；全部选股记录按日期倒序平铺，每页 100 条，明确展示选股日期、标的、买入价和各周期收益。点击股票代码不会离开策略页，而是在右侧加载真实 qfq K 线、标注选股日并集中展示当时因子值，重复收益不在 K 线下方再次出现。右侧 K 线与完整行情页采用相同操作：上下滚动缩放、左右滚动或拖拽平移，双击、键盘 `0` 或“重置”恢复；A 股收益数字按红正绿负显示。N 不是自然日，也不代表交易模拟。同一服务实例只允许一个回跑任务，避免重复任务争用 SQLite；只有勾选保存的回跑才会出现在“查看最近回跑”中。

`/strategies` 默认是策略列表，而不是创建表单：展示关联股票池、配置版本、更新时间和最近研究摘要；每条策略只保留“查看 / 编辑、测试选股、回跑”三个操作。空库会说明下一步并提供“创建策略”；`/strategies/new` 是独立创建页，`/strategies/{id}` 是单一编辑页。编辑页顶部集中放名称、股票池和说明，下面只保留可编辑的过滤条件、排序条件与筛选数量，不显示运行或回跑按钮，也不重复渲染只读条件或原始 JSON。因子选择、具名参数、过滤口径、比较方式、阈值、排序方向和权重均由真实 `FactorRegistry` 元数据生成，保存时接受后端同一契约校验；参数编辑只显示中文名称，稳定参数键和说明留在定义/API 中。保存后版本自动递增。

CN_A 启动时会在“全市场 A 股”池中幂等补齐内置的“放量跳空大阳线”和“放量大涨低位强势”，配置取自 Mac mini `stock` 的实际策略；同名策略已存在时绝不覆盖用户修改。新空库仍额外创建停用的“测试策略 · 成交额放量”。

策略配置带独立 `enabled` 状态。已启用策略允许正式每日选股；未启用策略在列表和工作台中灰显，仍可查看、编辑、测试和回跑，但 `POST /api/strategy-runs` 会明确拒绝正式运行。schema v18 升级会把既有策略保持为启用，避免升级后意外停跑。CN_A 启动会确保“全市场 A 股”池包含当时目录中的全部标的，并按名称补齐两条内置策略；同名记录存在时保留其全部配置和启用状态。新空库还会创建默认停用的成交额量比测试策略。初始化本身不执行策略，也不写运行结果。

API 为 `GET/POST /api/strategies`、`GET/PUT /api/strategies/{id}`、`POST /api/strategy-runs`、`POST /api/strategy-test-runs`、`GET /api/strategy-runs/{id}`、`POST /api/strategy-validations` 与 `GET /api/strategy-validations/{id}`；客户端不能提交或切换市场。

初始化测试策略使用 `cn_a.amount_ratio(period=20) > 1.5`，选择方式为 `all_matches`，没有人为评分或 Top N 截断。“全市场 A 股”池在每次服务启动时幂等补齐当前目录成员；运行期间新导入的标的不会即时加入，要到下次启动或显式补齐成员后才进入该池。

## 统一数据同步

每个 `MarketConfig` 直接声明稳定的具体 `source_key`、实现类名及能力类型。当前绑定为：`CN_A → cn_a_google_drive → CnAGoogleDriveDataSource`、`US → us_api → UsApiDataSource`、`CRYPTO → crypto_api → CryptoApiDataSource`。注册表只按 `source_key` 创建并校验实现身份。`source_type=google_drive` 不显示本地文件夹控件；US/CRYPTO 仍是明确但未实现的占位类。

所有来源使用同一任务入口：`POST /api/data-sync` 启动，`GET /api/data-sync` 查看状态。请求体固定为空 JSON `{}`；市场由服务启动参数固定，路径由服务进程已配置的数据源持有，客户端不能在同步请求中改变市场或目录。旧的 `/api/snapshot-import`、`/snapshot-import` 与目录选择接口暂时保留为兼容别名。

```bash
# 页面与未来外部定时任务调用完全相同的同步入口
curl -X POST http://127.0.0.1:8000/api/data-sync \
  -H 'Content-Type: application/json' -d '{}'

curl http://127.0.0.1:8000/api/data-sync
```

CN_A 数据源先读取固定 Drive 文件 `latest.json`，校验 `schema_version/product/chain_id`、full/update 的固定父目录、文件名、大小、SHA-256 和日期范围。update 必须按版本日严格递增，范围与前一文件重叠并把覆盖日向前推进；任一中间文件不可用就停止整条链。通过后才下载 ZIP，再复用原有 CN_A CSV/完整增量/qfq 入库规则。US/CRYPTO API 和分析服务调度器仍不在本轮范围。

### A 股日线双口径存储

当前主运行路径是“公开只读 Google Drive `latest.json` → 最新 full + 其后全部 update → 本地 ZIP/CSV 缓存 → SQLite 数据仓库 → 本地 qfq”。行情查询及因子计算只读取 SQLite 行情，不在请求时直接读 Drive；策略和数据库因子配置也保存在同一数据库中。首次同步会下载约 500–600MB 的压缩 full，解压后约 1.8GB，还需要预留 SQLite 和临时空间。分析系统通过本地配置的公开地址匿名读取，不需要 Google 账号、client secret 或 token：

```bash
PYTHONPATH=src python3 -m common_stock.cli web --market CN_A --port 8000

# 故障排查/兼容备用，不是 CN_A 页面主数据源
PYTHONPATH=src python3 -m common_stock.cli import-cn-a-snapshot \
  --source-dir /path/to/stock-trading-data
```

公开 manifest 地址只属于 A 股数据源。Git 中的 `src/common_stock/config.py` 在 `CN_A.data_source.public_manifest_url` 保存空占位符，US/CRYPTO 不配置该字段。仓库提供可复制的空模板：

```bash
cp config/public-data.example.json config/public-data.local.json
```

在复制出的 `config/public-data.local.json` 中填写真实地址：

```json
{
  "public_manifest_url": ""
}
```

example 文件可以提交和分发；真实 local 文件由 `.gitignore` 排除。程序优先读取 local 文件；不存在时读取 `config.py` 中 A 股专属的空配置，此时远端按钮置灰但本地同步仍可用。项目不包含 Google OAuth 授权路径，也不读取 client secret 或 token。`COMMON_STOCK_CN_A_CACHE_DIR` 可覆盖缓存位置；默认缓存位于 `~/Library/Application Support/common-stock/cache/cn-a-google-drive`，保留历史 ZIP 和安全解压目录。已成功文件由 SQLite 账本识别，后续同步不会重复下载或导入。

`drive_sync_runs` 保存每次同步的 chain ID、远端日期、成功/失败和文件计数；`drive_sync_files` 保存每个 full/update 的 Drive 身份、范围、大小、SHA-256、缓存路径、导入指标和失败分类。服务中断后再运行会将未完成状态标为 `interrupted` 并从第一个未成功文件恢复；账本必须是当前 source chain 的严格成功前缀。

schema v18 保留来源无关的 `data_import_runs` / `data_import_files`，并为策略增加启用状态。导入账本记录每次导入是 `manual` 还是 `automatic`、来自 Google Drive 还是本地文件、涉及的 full/update/快照名称、实际新增到 SQLite 的最早/最晚交易日、完成状态、行变化与 qfq 指标；展开后的文件明细仍展示数据包自身范围，因此 update 的重叠窗口不会污染顶部新增日期。没有新增行时顶部范围为空，不用修订或 skipped 文件伪造新增日期。工作台只提供“导入记录”入口，点击后按一次导入一行显示弹窗；每行可用三角展开文件和指标明细，默认不占用工作台正文。数据来自 `GET /api/import-history`；升级时会把既有 Drive 运行回填为手动远端导入。当前网页按钮创建的记录都是 `manual`，未来后台调用 `DataSyncJob.start(trigger_type="automatic")` 时会明确记为自动，不依赖猜测。

Web 启动后会在后台匿名读取一次 manifest，不下载 ZIP，也不消耗采集网站的下载额度。工作台首页展示 Drive 远端日期和 SQLite 本地日期，并提供“从远端同步”与“从本地同步”两个明确入口。检查期间按钮直接显示“正在检查远端版本”，日期一致时显示“已是最新”，两种状态都置灰而不伪装成正在导入。远端 HTTP 单次请求超时为 60 秒；探测失败后页面显示暂不可用并按 60 秒间隔再次尝试。远端入口只在公开源探测成功且存在待同步数据时可用。本地入口始终由用户显式选择 full/update 文件夹，不会因远端状态自动切换；空数据库只接受完整本地快照初始化。

同步启动后页面自动打开左右分栏的执行窗口：左侧按实际写入字节报告当前 ZIP 的已下载大小与百分比，并区分校验/解压/导入阶段；导入阶段按 CSV 累计已处理、新增、修订、未变行数，以及 qfq 完整重算标的数和追加行数。右侧保留最近 240 条安全日志，记录文件切换、下载里程碑、解压、每 100 个 CSV 的累计写入与 qfq 结果以及任务完成/失败，不包含 token、下载 URL 或原始异常。日志默认跟随最新一条；用户向上滚动时暂停跟随并显示“回到最新”，回到底部后自动恢复。关闭窗口只隐藏展示，不会中断后台同步。供应商 ZIP 中固定的 `timestamp.txt` 仅作为受限大小的版本元数据接受，不解压、不导入；其他非股票 CSV 成员仍会令安全校验失败。

导入使用有界工作池并行读取、GB18030 解码和逐行校验 CSV，默认最多 8 个 worker、在内存中最多预取约两倍 worker 数的标的。协调线程按稳定文件顺序消费结果，并且是唯一允许访问写事务的 SQLite writer；发现 raw 确有变化时，qfq 计算也交给工作池，完成后仍由同一 writer 在该标的单事务中替换 raw/qfq。并行不会改变每标的原子性、确定顺序或失败隔离。

数据包内 CSV 按 GB18030 读取，`sh/sz/bj` 文件名映射到 `.SH/.SZ/.BJ`。首行为说明、次行为中文表头时识别为完整快照；第一行直接表头时识别为增量窗口。完整包按标的比较并替换其完整历史；增量包只按 `(market, symbol, trade_date)` 插入、修订或跳过，不删除窗口外历史。成交量是股、成交额是人民币元，不再缩放；raw 保存 `pre_close`、流通/总市值和导入时间。缺失量额与价格保存为 `NULL`，`pre_close=0` 也按缺失处理。仍严格拒绝无效日期、代码错配、非有限/负数以及 `high < low`。最新非空股票名称更新目录并记为 `source=google_drive_snapshot`；空名称不覆盖已有元数据。

qfq 不依赖供应商复权因子：按日期升序累计 `close / pre_close`，再以最新有效原始收盘价为锚点，使最新有效 qfq close 等于最新有效 raw close；同日 OHLC 使用同一比例缩放。某行价格全部缺失或 `pre_close` 缺失/非正时，计算过程沿用前一个有效收盘价，并仅为 qfq 把缺失 OHLC 设为计算 close；raw 仍保持 `NULL`。这与旧 stock/xbx 的前收盘价复权语义一致。分析表的 `source=local_preclose_derived`，成交量和成交额仍保持 raw（包括 `NULL`）语义。完整快照任一 raw 差异仍完整替换该标的 qfq；增量出现新交易日，或 `open/high/low/close/pre_close` 任一价格字段修订时，基于合并后的完整 raw 历史重建该标的全部 qfq。停牌区间后的复牌记录如果同时出现价格断点，也只重建该标的完整 qfq，不再中止整个 update。只有成交量/成交额/市值变化时不重算价格序列，其中量额会同步到已有 qfq 行，目录最新市值会更新。

`instruments.latest_float_market_cap` 与 `latest_total_market_cap` 保存当前可获得的最新流通/总市值，单位均为人民币元，用于后续构造股票池，不代表策略运行时点的历史值。两个字段各自从 raw 历史选择最新非 `NULL` 记录，因此日期可能不同；项目不额外保存 `market_cap_as_of`。历史市值继续保存在 raw 日线。本轮不增加页面市值列或筛选，也不迁移 qfq 历史市值。

启动服务后，点击表格中的代码可打开该标的“前复权价格 + 原始成交量”JSON；响应明确返回 `adjustment=qfq` 与 `volume_basis=raw_shares`。也可直接访问 `/api/daily?symbol=000001.SZ&start=2026-07-01&end=2026-07-10`。服务启动不会自动下载日线历史。

CSV 命令仅在显式给出 `--catalog-db` 时同步已成功标准化的标的：

```bash
PYTHONPATH=src python3 -m common_stock.cli import examples/sample_ohlcv.csv \
  --catalog-db ./common-stock.sqlite3
```

首次同步创建记录，后续同步更新 `source/updated_at`。Canonical CSV 当前没有名称字段，新记录以 symbol 作为名称占位。未传 `--catalog-db` 时，原有导入、查看、策略与验证行为完全不写数据库，也不会产生 YAML 或其他持久化清单。

职责边界如下：

- 标的目录负责“这个规范标的是谁、最近来自哪个数据源”，SQLite 是唯一持久化权威。
- 行情快照负责某次运行使用的 OHLCV 内容；SQLite 标的目录当前不保存行情。
- 股票池是一次策略运行的输入集合，与只保存身份/元数据的 instruments 目录分离；本阶段不会从目录自动生成动态股票池。
- 因子、策略和验证只消费明确传入的 `DataSnapshot/universe`，不在内部查询或改写目录。

## CSV 数据契约

CSV 必须使用 UTF-8（可以带 BOM），首行必须恰好包含以下字段；字段次序不限，但缺失、重复或额外字段都会被拒绝：

```text
market,symbol,currency,timestamp,open,high,low,close,volume
```

每行表示一个已经完成的市场日线时段：

- `market`：2–16 位大写规范市场代码，首位为字母，其余可使用大写字母、数字、点、下划线或连字符，例如 `XSHG`、`XNYS`。推荐使用 MIC；适配器不会根据该字段猜测时区或交易日历。
- `symbol`：1–32 位大写规范标的代码，可使用大写字母、数字、点、下划线或连字符，例如 `600000`、`ACME`、`BRK.B`。
- `currency`：三位大写币种代码，例如 `CNY`、`USD`。同一 `market + symbol` 在一个快照中不得出现不同币种。
- `timestamp`：ISO 8601 时段完成时刻，必须包含明确 UTC 偏移或 `Z`，例如 `2026-01-30T15:00:00+08:00`。不同市场保留各自收盘时刻；所有比较按绝对时间执行。
- `open/high/low/close`：有限正数；`low` 不得高于开盘或收盘，`high` 不得低于开盘或收盘。
- `volume`：有限非负数。单位必须由数据制作者在同一数据集中保持一致，本系统不自动换算股、手或合约。

同一标的的行可以与其他市场标的交错，但它自身在文件中的时间必须严格递增，不能重复。适配器不排序、不去重、不自动修复、不做复权，也不验证某个日期是否为该市场真实交易日；违反结构或数值契约时会报告文件名和 CSV 行号。

仓库内 [examples/sample_ohlcv.csv](examples/sample_ohlcv.csv) 含两个市场、每个标的 22 根日线，可直接用于三个 CLI 命令。

## 关键语义

- `Instrument` 使用 `market + symbol + currency` 表达跨市场身份；稳定排序键为 `market:symbol`。
- `CanonicalBars` 是按时间升序、时间戳唯一的已规范化单标的行情；时间戳必须带时区。
- `DataSnapshot` 是不可变输入，并提供内容摘要。因子只通过 `history(..., as_of)` 读取决策时点及以前的数据；未来行情只由验证器读取。
- `FactorSpec` 参数化因子。首个内置因子 `volume_ratio` 默认为 20 日窗口，计算为“当日量 / 包含当日在内的最近 20 日均量”；不足窗口或均量为零时没有因子值。
- 过滤支持 `raw_value` 与 `percentile_rank`。百分位是 0 到 1 的含端点平均并列排名，1 始终表示更优；优劣方向由因子的 `higher_is_better` 声明。
- 所有过滤条件的百分位都基于完整的初始有效股票池计算。全部过滤完成后，只在存活股票池内重新计算各因子百分位，再按权重求平均分并取 Top N。
- 分数并列时按稳定的 `market:symbol` 升序选择，因此同一快照和配置得到相同 `run_id`、候选与 JSON 结果。
- `Validator` 以决策时点最后一根收盘价为基准，使用每个标的自身的第 N 根未来 bar 收盘价计算收益；跨市场不强行共用交易日历。未来 bar 不足会被标为缺失并从收益统计中排除。

## 模块

- `domain.py`: `Instrument`、`CanonicalBar(s)`、`DataSnapshot`
- `csv_adapter.py`: 严格 canonical CSV 导入与带行号错误
- `instrument_catalog.py`: 版本化 SQLite 标的目录、查询、启停、删除和导入同步
- `factors.py`: `FactorSpec`、`FactorEngine`
- `strategy.py`: `StrategySpec`、`StrategyEngine`、候选结果
- `validation.py`: `ValidationSpec`、`Validator`、统计结果
- `pipeline.py`: `RunContext`、`RunArtifact` 与确定性运行标识
- `cli.py`: CSV 导入摘要、区间查看、策略验证和 SQLite 目录管理命令

新增因子时，应在 `FactorEngine._compute_one` 中基于已经按 `as_of` 截断的 `history` 实现，以保持无未来函数边界。
