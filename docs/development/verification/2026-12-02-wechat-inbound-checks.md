# 微信漏消息修复检查记录

日期：2026-12-02。本页记录旧工作区 `803c164` 的初次修复检查，不代表正式发布状态。基于线上版本的复测和上线证据见[正式发布记录](2026-12-02-wechat-inbound-release.md)。

## 故障与改动

- 真实部署数据库确认：12 月 1 日 08:07 的修改时间指令未进入渠道消息和问答历史；08:22 的追问收到并回复，运行没有修改任务的工具记录。RSS 任务仍为 `0 9 * * *`、revision 1。
- 旧容器日志已不可查，不能把历史这一次丢失确定归因到某个分支。
- 修复两种可复现的静默丢失：未完成态直接忽略、去重记录已提交后派发失败无法重投。新增接收和轮询诊断；能力与恢复限制见[渠道说明](../微信iLink渠道.md#漏消息排查与修复2026-12-02)。

## 执行环境

Windows 宿主的 uv Python 3.13 被应用控制策略阻止执行，因此在独立 Linux Docker 容器内用锁文件安装依赖。PostgreSQL 16 使用本次单独创建的测试实例，不挂载生产数据，不连接生产网络。全量检查由 pytest-xdist 四个进程运行，各自使用一个不同的、以 `_test` 结尾的数据库。测试辅助插件只存在于容器的源码副本，没有添加到项目依赖或修改测试断言。

iLink 与模型在自动化用例中使用测试替身；数据库读写、约束、迁移和系统日志写入使用真实独立 PostgreSQL。以上不作为真实 iLink / 模型验收证据。

## 检查结果

|检查|结果|
|---|---|
|`uv run ruff check .`|通过|
|`uv run mypy app/`，Linux 默认平台|失败：两处既有 `subprocess.CREATE_NO_WINDOW` 的 `attr-defined`，分别在 `connectors/authorization.py:167`、`connectors/yangjibao.py:291`；本次未修改这两个文件|
|`uv run mypy app/ --platform win32`|通过，138 个源文件|
|全量 `uv run --no-sync pytest -n 4 --dist loadfile -p ea_worker_isolation`|530 通过，7 跳过，4 失败；覆盖率 81.92%，高于项目要求的 80%|
|`uv run pytest tests/test_wechat_channel.py tests/test_wechat_channel_integration.py tests/test_ilink_client.py tests/test_wechat_text.py -q --no-cov`|40 通过|
|`npm run lint`|通过|
|`npm run typecheck`|通过|
|`npm run test`|42 个文件、197 项通过|
|`npm run build`|通过；保留现有大于 500 kB 产物的构建提示|

全量失败均来自未修改的 `tests/test_connector_authorization.py`：

- `test_url_returns_before_process_exit_and_reuses_session`
- `test_slow_output_returns_starting_without_cancelling_worker`
- `test_split_authorization_code_waits_for_complete_url`
- `test_real_spawn_owns_descendants_and_hides_windows_console`

该文件单独运行结果为 21 通过、4 失败，同一组失败可稳定复现。现有 `_read_output` 使用 `re.sub(r"\S+$", "", buffered)`，由于 `$` 也能匹配末尾换行之前的位置，只有一行 URL 加换行时整条 URL 会被移除，授权链接直到 EOF 才能识别。这条既有授权路径与微信本次修改独立，未扩大修复范围。跳过项维持原测试的条件门禁，不计入已验收能力。

## 关键回归

- 未完成态不执行问答或审批；同一消息的完成态原地覆盖并只执行一次。
- 不完整记录跨 Handler / 存储实例保留，超时后提醒一次；提醒发送失败仍可重试；迟到完成态仍可覆盖。
- 入站去重写入之后发生异常，记录保持可重试，本批游标不提前推进。
- 已创建的 pending、running 或终态运行可继续投递；调度异常不会留下阻止重试的进程内标记。
- 没有 message_id 时，稳定 client_id 可关联正文与状态不同的增量和完成态。
- 真实数据库的时间筛选、唯一约束、旧版 received 记录兼容、诊断持久化和脱敏通过。

## 部署边界

当前运行服务来自外部发布的固定镜像，代码包含本地检出版本之外的通讯通道能力，不能直接用当前工作区整包覆盖。已读取运行版本并在隔离副本中逐项合并四个后端文件，相关 12 项回归通过；副本用于兼容性检查，不是一次发布。

本次没有重建或替换实际运行容器，没有修改生产订阅时间，没有补执行截图中的业务指令。正式上线须把修复合入运行版本对应的发布源码并走现有发布流程；真实手机端完成态投递及收发复测仍待进行。阶段五/七不标记整体完成。
