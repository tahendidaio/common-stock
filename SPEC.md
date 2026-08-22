# common-stock 产品与实现规格

本文档是项目当前范围、运行契约和进度的事实来源。状态以仓库内已经实现且通过测试的行为为准。

## 项目目标

构建一个最小、清晰、可复现的多市场选股效果验证系统，形成以下闭环：

`行情数据 -> 标准化快照 -> 因子计算 -> 策略过滤/排名 -> 候选标的 -> 未来 N 个交易时段收益验证 -> 统计结果`

系统应允许使用者导入和查看本地数据，明确区分决策时点可见数据与事后验证数据，并让同一数据快照和配置产生确定一致的结果。

## 非目标

- 当前生产主路径只实现 CN_A 公开 Google Drive 文件链；本地快照 CLI 保留为显式降级入口，US/CRYPTO 真实供应商尚未接入。
- 不模拟订单、撮合、滑点、手续费、持仓、资金曲线或组合再平衡。
- 不把不同市场强制映射到一个共同交易日历。
- Web 与 SQLite 只服务本机单用户研究，不提供远程多租户数据库服务或分布式计算。
- 当前不实现运行期间动态维护股票池；“全市场 A 股”池只在服务启动时幂等补齐当时目录中的标的，运行期间新增标的需等下次启动或显式补齐。
- 验证结果是候选标的的前瞻收益统计，不等同于可交易回测收益。

## 多市场架构与关键运行契约

1. 标的身份由 `Instrument(market, symbol, currency)` 表达。`market:symbol` 是稳定展示和并列排序键；同一 `market + symbol` 不允许出现冲突币种，同一 symbol 可以存在于不同市场。
2. `CanonicalBar` 表示已经完成并规范化的单个市场日线时段。时间戳必须带 UTC 偏移或 `Z`，代表该时段完成时刻；市场代码不隐式推导时区。
3. 每个标的的 bar 必须按绝对时间严格递增且不得重复。OHLC 必须为有限正数并满足区间关系，成交量必须为有限非负数。
4. `DataSnapshot` 是一次运行的不可变输入，并生成内容摘要。相同快照内容、决策时点、股票池和配置生成相同 `run_id` 与结果。
5. 因子只能读取 `timestamp <= as_of` 的历史。只有验证器可以读取 `timestamp > as_of` 的数据。
6. 未来 N 个交易时段按每个标的自身后续第 N 根 bar 解释；未来数据不足时标为缺失并从收益统计中排除。
7. 所有输出候选的最终并列顺序使用稳定标的键，不能依赖 CSV 行顺序、字典遍历偶然性或运行时间。
8. CN_A 远端数据只允许通过固定公开 HTTPS 地址匿名读取；分析项目不持有 Google client secret、access token 或 refresh token，测试不得依赖账号登录状态。
9. 项目不使用 YAML 标的清单。SQLite `instruments` 表只持久化标的身份、名称、币种、来源、时间与最新市值，不含启用状态；`(market, symbol)` 在数据库中联合唯一。DataSource 决定数据同步范围，未来股票池决定策略运行范围。
10. 服务启动时必须通过 `--market CN_A|US|CRYPTO` 明确运行市场。一个服务实例只服务一个运行市场；端口仅用于并发监听，绝不能用于推断市场。
11. 页面不提供市场切换。查询以及未来加入页面的添加、同步与验证操作，都必须由服务端自动限定到当前实例市场，客户端查询参数不能扩大该边界。
12. 每个运行市场使用独立 SQLite 文件：`~/Library/Application Support/common-stock/common-stock-cn-a.sqlite`、`common-stock-us.sqlite` 或 `common-stock-crypto.sqlite`。数据库不进入项目或 Git；CLI `--db` 只用于显式覆盖当前实例的文件位置。
13. 项目根目录 `seeds/` 只保存各运行市场的代码列表。实例启动时只读取当前市场 seed，只创建数据库中缺失的标的，绝不删除或覆盖用户维护的记录。seed 不保存行情、不表达启用状态，行情历史同步是独立任务。
14. A 股 seed 的基础信息由 AKShare 一次获取代码名称列表后补全；缺少 SDK 或网络失败时启动仍须成功，并以最小目录记录清楚标记“待补全”。US 与 CRYPTO 在适配器尚未配置时采用同一可见的待补全状态。
15. SQLite 目录、行情快照和策略股票池职责分离：目录管理身份与元数据，快照承载 OHLCV，股票池是单次运行显式输入；策略引擎不隐式扩大股票池范围。
16. A 股目录身份固定为 `market=CN_A`、`symbol=完整市场后缀代码`（如 `600519.SH`）。不新增 exchange 字段；文件适配边界根据 `sh/sz/bj` 文件名映射 `.SH/.SZ/.BJ`。
17. `CN_A` Web 启动不等待外部网络。HTTP 初始化后由单个后台任务调用 AKShare 全量代码名称接口，再在内存中匹配待补全的种子记录；成功才更新名称与来源，失败保留待补全并在下次启动重试。页面/API 只展示安全状态摘要，不暴露原始供应商异常。US/CRYPTO 当前明确为适配器未配置。
18. CN_A 行情只从公开 Drive full/update 链或用户明确选择的本地数据包进入；项目不包含按供应商 API 拉取日线的备用路径。
19. Drive 数据包的成交量单位固定为股、成交额固定为人民币元；raw 保留供应商字段，本地 adjusted 表只保存按 `pre_close` 派生的 qfq 价格和原始量额。
20. 服务启动只做匿名 manifest 版本探测，不自动下载或导入行情；远端与本地同步均由用户在工作台明确触发。
21. 下载缓存必须按 manifest 声明的大小和 SHA-256 校验；成功账本构成当前 source chain 的严格前缀，失败文件不得推进本地覆盖日期。
22. 远端读取不得发送 Authorization、cookie 或本机账号信息；日志和页面不得输出完整下载 URL 或原始异常。
23. A 股主数据路径为固定 Google Drive `latest.json` 声明的最新 full 及其后全部 updates。必须在下载前校验 schema/product/chain ID、固定父目录、文件身份、大小、SHA-256 和日期范围；任一文件不可用必须停止。SQLite 是入库后的唯一运行数据仓库。
24. Drive ZIP 内 CSV 使用 GB18030，文件名 `sh/sz/bj` 映射 `.SH/.SZ/.BJ`。说明行+中文表头是完整快照，首行直接表头是增量窗口。完整模式按标的替换历史；增量模式按 `(market,symbol,trade_date)` 插入、修订或跳过，不删除窗口外数据。raw 保存原始 OHLC、`pre_close`、股数成交量、人民币元成交额、流通/总市值与导入元数据。仍严格拒绝结构错误、代码错配、非有限/负数与 `high < low`；非空名称更新目录并标为 `google_drive_snapshot`。
25. 本地 qfq 按完整 raw 历史升序累计 `close/pre_close`，并以最新有效 raw close 为锚，使最终有效 qfq close 等于最终有效 raw close；同日 OHLC 共用 scale，量额保持 raw（包括 `NULL`）。价格缺失或 `pre_close` 缺失/非正的行仅在 qfq 计算中使用前一个有效 close，并以计算 close 代替缺失 OHLC，不得回写或覆盖 raw。分析记录明确 `source=local_preclose_derived`。完整模式任一 raw 差异仍完整重建。增量新增行必须全部位于历史末尾：交易日序列直接连接时，逐根比较 `pre_close` 与上一有效 `close`，连续则直接追加，价格断开则按除权断点完整重建。若本地市场交易日代理证明两行之间存在市场交易日但该标的没有记录，视为可能的停牌区间；价格链连续时直接追加，复牌时价格断开则基于合并后的完整 raw 历史仅重建该标的 qfq，不得中止同一数据包中的其他标的。历史价格修订、旧日期回填或既有 qfq 尾部不完整仍完整重建。仅量额/市值修订不重算价格序列，但量额须同步到 adjusted，目录最新市值须更新。全部输入行一致时跳过。
26. Web 的 A 股主操作是异步同步公开只读 Google Drive 数据链。任务保持进程内单实例锁，报告远端/本地覆盖日期、连续性、文件导入/跳过/失败、行变化及 qfq 进度；公开地址未配置或不可达时禁用远端操作。同步启动后必须显示可关闭但不中断后台任务的左右分栏执行窗口；状态至少包含当前阶段、ZIP 文件名与字节下载进度、CSV 导入进度、已处理/新增/修订/未变行数及 qfq 完整重算/追加数量。右栏最多保留最近 240 条带时间的安全日志，覆盖任务、文件、下载里程碑、解压、分批 CSV/qfq 和最终结果，不得暴露下载 URL 或原始异常。Drive ZIP 只允许股票 CSV 与固定的受限大小 `timestamp.txt`；元数据文件不进入解压目录或导入流程。
26a. 分析系统从配置文件读取 HTTPS 地址，匿名读取公开 manifest，并由 manifest 中的 file ID 构造公开 ZIP 地址，不包含 OAuth 授权命令或凭据文件。该地址只属于 A 股数据源：Git 中 `config.py` 的 `CN_A.data_source.public_manifest_url` 保存空占位符，US/CRYPTO 保持未配置；仓库提交空白的 `config/public-data.example.json`，部署者将其复制为被忽略的 `config/public-data.local.json` 并填写实际地址，本地文件优先。地址为空时关闭远端入口。默认缓存位于 Application Support，保留历史 ZIP/解压文件，可通过明确环境变量覆盖。
26b. CSV 导入采用有界并行 reader 与单一 SQLite writer；每标的原子提交、失败隔离与确定性语义不得因并行化改变。
26c. schema v16 新增 `drive_sync_runs` 和 `drive_sync_files`。Web/Repository 启动必须自动迁移，并在每次启动执行 `CREATE TABLE/INDEX IF NOT EXISTS` 与列结构校验。文件成功记录必须构成当前 source chain 的严格前缀；中断状态在下次同步标记失败并从第一个未成功文件重试。
26d. schema v17 新增来源无关的 `data_import_runs` 和 `data_import_files`。每次导入必须持久化 manual/automatic 触发方式、Drive/本地/API 来源、数据包名称与类型、实际新增到 SQLite 的最早/最晚交易日、状态、文件计数、行变化与 qfq 指标；run 顶部范围只能来自真正插入的新行，不得纳入 skipped 文件、update 重叠窗口或仅修订的既有行。文件明细继续保留各数据包声明的完整范围。启动时把既有 Drive 账本幂等回填为手动远端记录；旧指标无法证明新增范围时保持为空。工作台仅提供入口，点击后在弹窗中按一次导入一行展示，每行默认收起并可用三角展开文件与指标明细；记录不得默认铺在工作台正文。数据来自只读 `GET /api/import-history`，标的目录不再承载任何导入控件。
27. `instruments` 仅增加可空的 `latest_float_market_cap` 与 `latest_total_market_cap`，单位为人民币元，不增加 `market_cap_as_of`。两个字段各自取该标的 raw 历史中最新非 `NULL` 值，用作当前股票池快照。历史市值的权威来源仍为 raw；本轮不增加页面/API 筛选，也不迁移或回填 qfq 市值。
28. CN_A Web 必须同时提供“从远端同步”与“从本地同步”两个用户明确选择的入口。远端入口只在公开源已配置、探测成功且有待同步数据时可用；地址缺失、检查中或 Drive 不可达时必须置灰。本地入口必须由用户选择并校验 full/update 目录，选择成功后启动本地同步；不得因远端状态自动切换模式。空 SQLite 只能从完整本地快照初始化。
29. 每个 `MarketConfig` 必须声明稳定的 `source_key/implementation/source_type`，工厂按 key 创建后必须校验身份。当前绑定为 `CN_A/cn_a_google_drive/CnAGoogleDriveDataSource`、`US/us_api/UsApiDataSource`、`CRYPTO/crypto_api/CryptoApiDataSource`；前端仅用 `source_type` 判断控件能力。
30. 所有数据源统一使用 `POST /api/data-sync` 启动异步同步，并用 `GET /api/data-sync` 读取状态。CN_A 请求体可以且只能携带 `source=remote|local`，空对象为兼容旧客户端按远端处理；不能携带市场、路径或标的。本地目录必须先通过独立目录选择接口校验。旧 `/api/snapshot-import` 与 `/snapshot-import` 暂作兼容别名，不再是页面主入口。
31. 通用同步编排只负责 DataSource 批次获取、有界并行读取、稳定消费顺序、单 Repository writer、后台锁与状态指标。每个批次必须带 `market/source_type/identity/payload`。价格复权、历史修订判定及其他市场规则属于 `MarketDataProcessor`；当前 CN_A 的 CSV、`pre_close`、完整/增量合并和 qfq 规则不得搬入通用层。
32. 页面和未来外部定时任务必须调用同一 `/api/data-sync`。本轮实现 Google Drive 读取与账本，不实现分析服务自身调度器或 US/CRYPTO 供应商。
33. CN_A 日线行情页面固定读取 `adjusted_daily_bars`：OHLC 为本地 qfq 前复权价格，成交量和成交额保持 raw 语义。页面不提供市场选择，不加载因子或策略。最终行情查询仍使用完整 `.SH/.SZ/.BJ` symbol；用户输入阶段允许通过只读 `GET /api/instrument-suggestions?q=...&limit=...` 对当前目录的代码或名称做包含匹配，返回最多 20 个轻量候选并在下拉框中选择，禁止模糊文本直接进入行情接口。
34. 通用 K 线壳不得硬编码跨市场成交量语义。`MarketDataDisplayConfig` 必须声明价格标签/单位、`default_lower_metric_key`，以及各底部指标的 key、bar 字段、标签、单位、缩放和可选性；API 以 `display_spec` 返回，前端据此读取与呈现。当前 CN_A 默认底部指标为原始成交额（`amount / 100,000,000`，亿元），原始成交量（股）保留在十字线单日读数中；US 显式预留原始成交量为默认指标，CRYPTO 显式预留 quote turnover 为默认指标，但后两者尚无真实行情实现。
35. 新行情接口 `GET /api/market-data/daily` 只读当前实例市场，严格接受 `symbol/start/end/limit/offset/order`，其中 `order` 仅允许 `asc/desc`；CN_A symbol 必须是完整 `.SH/.SZ/.BJ`，且必须存在于当前目录。分页默认 1000、单页最大 2000、offset 最大 200000。返回排序、qfq/raw 口径、display spec、总数、分页状态和 bars。原 `/api/daily` 保持兼容。
36. K 线图内交互以范围按钮的数据作为初始窗口：触控板纵向滚动以指针为中心缩放横轴，横向滚动只平移，Shift+滚轮兼容横向平移；一次惯性手势锁定单一意图，避免斜向输入重复缩放和平移。拖拽也可平移，双击、重置按钮或键盘 `0` 恢复初始范围。K 线、市场配置的底部指标和十字线必须共享同一可见窗口；图内操作不得触发同步或绕过行情 API 分页上限。
37. 非“全部”范围向左接近缓存边界时，页面可通过同一只读行情 API 以 `end + order=desc` 请求更早一页，反转为升序后按交易日合并去重。历史请求必须单飞；前插数据后同步偏移当前窗口、初始范围与十字线索引，避免画面跳动。当前页每次最多 500 日、总缓存最多 12000 日；空页或不足一页即标记最早历史，失败允许用户再次向左重试。按需加载不得触发同步或写数据库。
38. 当前只实现手动股票池。`manual_stock_pools` 使用稳定 id、当前实例 market、名称、可选说明和时间戳；`manual_stock_pool_members` 使用 `(pool_id,instrument_id)` 主键与 added_at，删除池时仅级联删除成员关系。所有仓储和 API 查询必须同时约束当前实例 market，客户端不得提交 market，重复成员与跨市场标的必须拒绝。策略配置引用稳定 pool id；条件池和 AI 筛选仍不实现。
39. 根路径是单市场研究工作台，所有现有页面共享固定全局导航与运行上下文线；移动端导航允许横向滚动。工作台摘要只能读取真实 SQLite 与同步状态，至少包括当前市场、标的总数、手动池数、最新 qfq 行情日期和同步状态，不伪造指标、不触发同步。数据同步与导入记录只由工作台承载，不设独立导航、工作流入口或标的目录导入区；原跨页面快捷入口必须替换为真实的每日选股结果。`/instruments`、`/pools` 与 `/market` 保持可达，现有 API 兼容。
39b. 工作台每日选股只读取持久化的 `strategy_runs.run_kind='formal'` 与对应 `strategy_run_candidates.selected=1`，禁止把 test 运行或 validation 回跑冒充每日结果。`GET /api/daily-selections` 必须先确定策略，再返回该策略最近 30 个正式结果日及每天入选数；同策略同日有多次正式运行时使用最新一条 run。工作台按策略、日期卡片两层切换，主区固定请求并展示前 10 条和总数；总数超过 10 时提供查看全部弹窗，弹窗可按 API 单页最大 200 条连续读取完整清单。现有两张策略运行表是每日结果权威，不重复创建 `daily_screen_result`。
39a. Schema 初始化只允许发生在服务启动、显式初始化或新 Catalog 实例首次使用时；同一实例的普通读取不得重复取得 `BEGIN IMMEDIATE`。正式 SQLite 使用 WAL 允许同步 writer 与页面 reader 并行，读取入口仍不得伪装成 writer；真正的并发写入继续串行。工作台摘要使用计数和索引可达的最新日期查询，根页面不得重复请求同一摘要。
40. 因子以稳定 `factor_id + version` 注册，并声明类型参数、lookback、输出元数据、字段口径和可用时间；策略保存引用与具名 params，运行内相同组合去重。禁止按策略复制的因子实例、表达式 DSL 和 AI 因子。CN_A seed 因子 `cn_a.amount_ratio@1` 启动时注册到 SQLite：当日 `raw_CNY amount` 除以包含当日在内的 N 日平均原始成交额，默认 N=20；缺失值或非正均值无输出，收盘后可用。未知因子必须明确拒绝。
40a. schema v19 新增 `python_factor_definitions`。因子页面允许当前本地用户提交完整元数据及同时定义 `lookback(params)`、`compute(bars, params)` 的 Python 源码；测试接口必须使用真实 SQLite 行情但不落定义，发布接口必须编译并校验默认参数 lookback 后，以同一 factor id 的下一个不可变版本写库。启动注册 seed 因子时使用固定市场/id/version，缺失则写入，同版本存在则保留且不得覆盖。运行时注册表合并代码定义与当前市场启用的数据库定义，发布成功后策略保存和执行立即可见，不依赖重启。普通候选的数据库因子执行异常只令该候选无输出，页面测试必须返回明确错误。该能力是可信本地代码执行，不提供沙箱，不得向不可信用户开放写接口；用户定义随 SQLite 备份迁移，不随 Git 源码迁移。
41. 策略必须绑定当前市场手动股票池。raw/percentile/rank 过滤的截面 scope 是过滤前初始有效股票池，各条件独立计算后 AND；过滤全部完成后只在通过集合重新做加权排名。选择支持固定 Top N 或 `all_matches`，后者不得因无评分而隐含截断。过滤并列为平均名次，评分并列为最小名次，最终同分按 symbol 稳定排序。全局市场门控本轮不实现。
41a. `strategy_configs.enabled` 是严格布尔状态。v18 迁移将既有策略设为启用；新建 API 未提供该字段时也保持兼容并默认启用。未启用策略必须在策略列表和工作台灰显，仍允许查看、编辑、测试选股和回跑，但正式 `strategy-runs` 必须在任何计算或落库前拒绝。CN_A 仅在策略表为空时创建一条默认停用测试策略；已有任意策略时不得新增或覆盖。补种不得自动执行或写运行记录。
42. 策略执行只读取 `trade_date <= decision_date` 的 adjusted qfq 数据，且成员必须有决策日 bar 才可用。单日测试和区间回跑共用同一选择器；临时测试不修改正式策略定义。回跑由用户指定开始/结束日期，系统仅取区间内且能为最大未来周期留出足够市场交易日的决策日，单次最多 500 日；按标的自身未来第 N 根可用日线计算总体及逐日 `count/mean/median/hit_rate`。是否持久化由请求中的布尔选项明确决定，默认不落结果；不论是否保存，计算结果相同。仅输出候选与统计，不创建订单、仓位、费用或交易模拟。

## 核心模块职责

- `domain.py`：跨市场标的、规范化 OHLCV、不可变数据快照及其摘要。
- `csv_adapter.py`：严格校验并导入本地 canonical CSV；提供来源和行号错误信息。
- `instrument_catalog.py`：版本化 SQLite 模式、标的 CRUD、市场过滤和快照同步边界。
- `stock_pool.py`：当前市场手动股票池、成员关系、严格校验及小表事务边界；不读取日线或执行策略。
- `config.py`：定义运行市场、市场范围、seed 文件和按市场隔离的 Application Support 数据库路径。
- `config.py` 的 `MarketDataDisplayConfig`：定义各市场价格、默认底部成交指标及其字段、标签、单位和缩放，避免通用图表假定成交指标等价。
- `data_sync.py`：DataSource/原始批次/MarketDataProcessor 契约、统一同步编排、单任务状态和 API 数据源占位边界。
- `data_source_registry.py`：以稳定具体 `source_key` 注册工厂，创建并校验 MarketConfig 指定的 DataSource 实现；不按市场或类型猜测。
- `google_drive_sync.py`：公开 Drive manifest/文件链读取、source chain 连续性、ZIP 缓存/安全解压、同步账本与 CN_A 编排。
- `snapshot_import.py`：`LocalSnapshotDataSource`、CN_A CSV 解析、`CnAMarketDataProcessor`、完整/增量合并、qfq 派生及单写者 `CnADailyBarRepository`。
- `seeds/`：仅用于首次/增量初始化的市场代码列表，不是运行时权威目录，也不保存基础信息或行情。
- `factors/`：`id/version/typed params/lookback/output metadata` 契约与兼容因子引擎。`factor_seed.py` 声明按市场注册到 SQLite 的 seed 因子；`database_factors.py` 负责校验、固定 seed 版本注册、不可变发布、真实行情试跑和动态注册表合并。根目录旧 `strategy.py` 等继续服务早期合成快照兼容链路。
- `strategies/`：类型化配置、SQLite 策略仓储、单日测试与区间回跑共用的 point-in-time 选择器、多周期收益、因子历史及可选结果持久化边界。
- `validation.py`：逐候选未来收益及数量、均值、中位数、胜率统计。
- `pipeline.py`：组合一次确定性运行并产出 `RunArtifact`。
- `cli.py`：CSV 导入摘要、单标的区间查看、策略与验证运行，以及本地 CN_A 数据包导入。
- `web.py` 与 `web_assets/`：自动迁移数据库的本地研究工作台、标的/股票池/因子/策略/行情页面、按 source type 展示的同步控件与统一 `/api/data-sync`。
- `market.html/market.js/market.css`：CN_A 前复权日线 K 线页面、Canvas 蜡烛与成交区、范围切换及共享十字准线。
- `example.py`：无需文件输入的合成数据示例。

## 数据、因子、策略与验证主链路

当前同时保留两条明确分层的运行链路：

1. 兼容链路：canonical CSV 生成不可变 `DataSnapshot`，再由旧 `FactorEngine/StrategyEngine/Validator` 产生确定性的 `RunArtifact`；该链路默认只在内存中运行。
2. 本地工作台链路：Web 实例根据显式 `--market` 初始化并迁移独立 SQLite，读取当前市场 seed，只补充缺失目录记录。
3. CN_A 通过 `CnAGoogleDriveDataSource` 取得并校验 full/update 文件链，缓存后复用严格 CSV 解析与单一 Repository writer，原子更新 raw/qfq 和目录元数据。
4. 手动股票池提供稳定策略范围；策略配置只引用注册表中的因子版本和具名参数，不复制因子实现。
5. 单日测试和区间回跑在每个决策日只读取 `trade_date <= decision_date` 的 qfq/原始量额口径；过滤前截面、过滤后评分和最终并列顺序均确定。
6. 回跑为同一批候选读取每只标的自身未来第 N 根可用日线，可一次计算最多 10 个周期；默认不保存，显式保存时才写入版本化 SQLite 验证及观察表。
7. Web 结果页只消费持久化运行结果或等价稳定响应，并通过受策略/运行/验证身份约束的接口按需计算因子历史。

## 与旧 stock 兼容的已确认语义

- 因子通过 `FactorSpec` 参数化，并显式声明“数值越高越好”或“越低越好”。
- 过滤支持 `raw_value` 和 `percentile_rank`。
- 过滤百分位统一在完整的初始有效股票池上计算，1 表示更优，使用 0 到 1 含端点的平均并列排名。
- 全部过滤通过后，在存活股票池内重新排名，再按非负权重评分并取 Top N。
- 早期合成快照兼容链路保留成交量量比行为；SQLite 链路通过版本化注册表向 CN_A 因子库暴露 seed 成交额量比与用户发布因子，缺少完整 lookback 或必要源值时不输出。
- 因子计算严格不读取决策时点之后的数据；相同快照和配置必须可重复。

## 当前状态

### 已完成

- 多市场领域模型、不可变快照与确定性摘要。
- 参数化 20 日量比及无未来数据读取边界。
- 初始池原始值/百分位过滤、过滤后重排、加权 Top N 和稳定并列排序。
- 按标的本地未来交易时段进行收益验证与统计。
- 合成多市场运行示例及兼容链路行为测试。
- 严格本地 CSV 适配器，包括字段、标识、时区、时间顺序、重复、有限数值、OHLC、成交量和币种冲突校验。
- 跨市场样例 CSV，以及导入摘要、单标的区间查看、量比策略验证三个 CLI 命令。
- CSV 导入、多市场同名标的隔离、坏数据拒绝与 CLI 端到端测试。
- README 的 CSV 数据契约、CLI 示例与运行说明。
- SQLite schema v18，包含规范化目录、raw/qfq、股票池、带启用状态的策略/回跑、Drive 专用账本与统一导入记录；启动自动迁移/补建新表或字段，遇到更高未知版本会停止。
- 目录创建、查询、按市场列出和需确认的永久删除 CLI；数据库路径可注入。
- CSV 通过显式 `--catalog-db` 创建或更新目录记录；同步范围由 DataSource 决定。
- 目录联合唯一、市场隔离、坏输入、原子币种冲突拒绝、CSV 同步及 CLI 安全删除测试。
- 第一个网页模块：本地只读标的目录查询页，直接读取 SQLite 权威目录，支持代码/名称筛选，并提供加载、空与错误状态。
- 默认 SQLite 路径配置：目录 CLI 与 Web 服务使用 Application Support 下按市场隔离的数据库，同时保留 `--db` 临时覆盖。
- 多市场单实例运行模型：`--market CN_A|US|CRYPTO` 显式选择市场，按市场隔离数据库，只加载当前市场 seed，并由服务端强制查询范围；页面不提供市场切换。
- A 股 seed 基础信息异步补全：服务先可用，再以单后台任务调用 AKShare 一次获取代码名称列表；成功更新目录，失败不阻断启动并保留重试状态。
- A 股日线双口径存储：Drive 数据包保存 raw 并按 `pre_close` 重建 qfq。Web 日线 API 固定读取分析表并声明来源与量纲。
- Google Drive full/update 主路径：固定 manifest 身份、chain SHA/范围连续性校验、本地历史缓存、持久化文件前缀账本，以及 GB18030/raw/qfq 原有事务语义。
- 页面手动数据同步：异步后台任务、重复启动保护、进程实例 identity，以及进度/成功/失败/写入数量状态 API；处理当前 DataSource 输出的范围。
- CN_A 日线 K 线模板：标的池代码入口、完整代码查询、常用时间范围、qfq 蜡烛与市场配置驱动的成交区、共享十字准线和严格分页只读 API。
- SQLite 策略运行链路：版本化策略配置、固定 Top N / 全部匹配、单日测试选股、候选漏斗/排名，以及按明确日期范围和标的未来 N 根日线执行的区间回跑；回跑结果可选择是否持久化，不包含交易模拟。
- 策略结果页面：测试选股以初始池、数据有效、通过过滤、最终入选漏斗和入选标的表展示；区间回跑沿用旧 `stock` 的多周期研究读法，一次输入最多 10 个未来交易日周期，同一选股日只执行一次因子/策略，再横向计算各周期收益。测试与回跑明细均显示股票代码与名称，并以每页 100 条平铺；点击标的在同一结果区右侧读取真实 qfq 日线、标注选股日。K 线悬停固定展示该日开、高、收、低和涨跌幅，并按该日 point-in-time 数据动态计算当前策略实际引用的因子。回跑汇总先展示选股总次数，再依次展示各周期胜率、平均收益率与有效样本数；明细保留选股日期、标的、买入价和各周期收益，不重复展示收益或技术标题。右侧 K 线与完整行情页统一支持缩放、平移和重置。结果页明确显示本次回跑是否保存；列表只提供已保存回跑的最近结果入口。A 股收益数字使用红正绿负，原始 JSON 不作为默认用户界面；单实例只允许一个回跑任务。
- 策略网页采用列表优先的信息架构：`/strategies` 展示真实策略、关联池、版本、启用状态和最近研究记录，每条策略只提供查看/编辑、测试选股和回跑；不再向用户暴露分开的“正式运行 / 效果验证”。回跑弹窗依次配置时间范围、未来收益周期和是否保存，默认不保存。创建位于 `/strategies/new`，编辑位于 `/strategies/{id}`。编辑页只保留一份可操作配置：名称/股票池/说明/启用状态置顶，其下是过滤、排序与筛选数量，不显示运行或回跑按钮，不重复显示只读条件、技术侧栏或原始 JSON。编辑器从当前市场真实因子注册表生成过滤/排序规则控件，允许维护因子引用、类型参数、raw/percentile/rank 过滤口径、比较方式、阈值、排序方向和正权重；参数控件只显示中文名称，技术键与说明保留在元数据。筛选数量填写正整数映射为 `fixed_count`，留空映射为 `all_matches`，不要求用户理解内部选择模式。除明确的默认停用初始化示例外，不显示伪造策略或统计。
- 因子库：`/factors` 与 `GET /api/factors` 序列化当前市场代码及 SQLite Python 因子元数据。`FactorDefinition` 以 `logic_template` 提供可复用的中文逻辑占位符，以参数 schema 提供稳定键、中文名称及解释，以 `output_description` / `output_example` 提供输出意义和例子；列表只突出“逻辑 / 参数 / 输出”，不按 factor id 硬编码文案。每项可通过 `/factors/{factor_id}/{version}` 进入详情，对应 API 为 `GET /api/factors/{factor_id}/{version}`；详情仍优先三项业务说明，版本、lookback、输入字段口径、频率、可用时点和支持市场默认折叠为技术口径。`/factors/new` 创建数据库因子，数据库版本可从 `/factors/{factor_id}/{version}/edit` 复制为下一版本。`POST /api/factors/test` 使用真实行情试跑且不保存，`POST /api/factors` 发布不可变版本。同一参数元数据继续供策略详情渲染。客户端不能传 market 或其他查询参数。CN_A 启动注册一个 SQLite seed 因子，其他数据库因子数量动态增加。
- 新 CN_A 运行库幂等注册成交额量比 seed 因子；当前市场策略为空时创建“全市场 A 股”手动池与默认停用的成交额量比测试策略。测试策略使用 `cn_a.amount_ratio(period=20) > 1.5` 严格 raw 过滤、无评分、`all_matches` 全部输出。已有任意策略时不得新增或覆盖。全市场池只在启动时补齐当前目录成员，不在运行期间动态追随导入。

### 自动化验证基线

- 标准库测试套件不依赖真实 token、供应商网络或生产 SQLite。
- 已覆盖兼容 CSV/因子/策略链路与 CLI、SQLite 自动迁移/补表、Drive full+updates 幂等入库、缺口拦截、坏 update 停链、匿名公开读取，以及股票池、因子、回跑和 Web 市场边界。
- 浏览器交互的自动化与截图回归仍未建立；Canvas K 线手势、策略编辑器动态控件和长时间全量导入仍依赖人工验证。

## 后续任务与完成标准

### P0：真实 Drive 验收

完成标准：在非生产 SQLite 上通过匿名公开地址完成首次 full+updates 同步，核对远端/本地截止日期、文件 SHA、账本、raw/qfq 行和页面状态；第二次同步必须零下载、零重复导入。

### P1：数据库因子运维增强

完成标准：在可信本地编辑与不可变版本的基础上，按实际需要增加定义导出/导入与启停操作；不得削弱稳定版本引用、point-in-time 行情边界或明确错误反馈。

### P1：数据质量报告

完成标准：在严格拒绝结构错误之外，能够报告每标的日期断点、零成交量、异常价格跳变等可配置警告；报告本身不静默改写数据，并可输出 JSON。

### P1：扩展其他市场数据源

完成标准：决定是否支持 ETF、指数、US 与 CRYPTO 真实数据源；每种新增资产都有稳定身份和数据口径测试。若未来接入需要凭据的供应商，凭据不得进入仓库，契约测试不得依赖实时网络。

### P2：结果比较、导出与浏览器回归

完成标准：能够并排比较多个策略或回跑结果并导出稳定 JSON/CSV；为关键页面和 Canvas 交互建立无生产数据库依赖的浏览器自动化与截图基线，展示层继续只消费稳定接口，不复制策略逻辑。

## 如何查看当前进度

1. 阅读本文档的“当前状态”和“后续任务与完成标准”。
2. 运行 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -v` 查看当前可验证行为。
3. 运行 `git status --short` 查看工作区文件；本项目目前尚无首个提交，因此新增文件会显示为未跟踪。
4. 按 README 中的命令运行样例和 CLI，输出 JSON 即为当前可观察产物。
5. 标的目录只查看指定 SQLite 文件；项目没有 YAML 清单，也不应从 README、源码常量或行情文件推断另一个持久化目录。
