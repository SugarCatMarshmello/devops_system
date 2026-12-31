# 腾讯云 EventBridge 实例事件推送与降级配置指引（M3 运维操作手册）

> 适用系统：云资源运维后台（CMDB / Asset Ledger）
> 数据来源统一口径：**实例生命周期事件（腾讯云事件总线 / 状态差量巡检）+ 性能指标（云监控接口轮询）+ 租用与费用流水（费用中心）+ 业务调用量（自有平台数据库只读汇总）**。
> **红线说明**：7 台服务器（TheWake 侧 4 台 Lighthouse + Qubex 侧 3 台 CVM）均为非 GPU 业务与支撑服务器，不产生模型训练日志，对外材料与汇报严禁表述为“训练日志”。

---

## 一、当前默认运行模式（零公网暴露降级链路）

由于当前 CMDB 部署环境暂未对外开放公网 HTTPS 端口，系统默认采用**内网零暴露安全模式**：

1. `.env` / 系统配置中默认开启 `ENABLE_EVENT_FALLBACK=true`：
   - 内置 APScheduler 每 **5 分钟**自动执行 `tencent_events_fallback_5m` 任务；
   - 调用只读 CAM 凭证拉取 `cvm:DescribeInstances` 与 `lighthouse:DescribeInstances`，与本地 `cloud_instance` 主表状态做差量比对；
   - 一旦检测到状态变化（如 `running -> stopped`、`stopped -> running`）或新实例上线，立即生成幂等合成事件写入 `instance_event` 表，并在发生非预期停机时推送飞书 / SMTP 邮件告警。
2. `TENCENT_WEBHOOK_TOKEN` 默认留空：
   - 当令牌为空时，`POST /api/tencent/events` 自动处于**关闭保护态（返回 HTTP 403）**，杜绝未授权外部请求写入。

---

## 二、切换/启用腾讯云 EventBridge 实时推送配置步骤

当未来为 CMDB 配置好反向代理公网 HTTPS 域名（仅需暴露 `/api/tencent/events` 路径）时，按以下步骤启用实时推送：

### 步骤 1：在 CMDB 生成并配置长随机令牌

1. 生成不少于 32 位的随机十六进制令牌，例如：
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. 在 CMDB 后台 **「系统配置 -> 腾讯云数据流 -> EventBridge 回调鉴权令牌 (TENCENT_WEBHOOK_TOKEN)」** 中填入该令牌并保存（或写入 `.env` 的 `TENCENT_WEBHOOK_TOKEN=<令牌>`）。
3. 组装完整 HTTPS 回调 URL：
   ```text
   https://<你的CMDB公网域名>/api/tencent/events?token=<刚才生成的随机长令牌>
   ```
   > 若未来接入第 2 个腾讯云账号，可在回调参数追加 `&account_id=<后台云账号ID>` 以精确标记事件归属账号。

### 步骤 2：腾讯云事件总线（EventBridge）新建规则

1. 登录腾讯云控制台，进入 **事件总线（EventBridge） -> 云服务事件集（default） -> 事件规则 -> 新建**。
2. 填写规则名称（如 `cmdb-instance-lifecycle-push`），在 **事件模式** 中配置 JSON 匹配规则（同时覆盖云服务器 CVM 维护/状态事件与轻量应用服务器 Lighthouse 4 类事件）：
   ```json
   {
     "source": [
       "cvm.cloud.tencent",
       "lighthouse.cloud.tencent"
     ]
   }
   ```
   > **已知范围说明（A7.2）**：CVM 支持完整的实例状态与维护类事件；轻量应用服务器（`lhins-*`）官方仅开放 `StartInstance`、`StopInstance`、`RebootInstance`、`ResetInstancePassword` 4 类事件，**不含宕机、创建与销毁事件**（新增与退租以流 3 费用中心账单/订单及 5 分钟状态差量轮询兜底为准）。
3. 配置 **事件目标**：
   - 目标类型选择 **消息推送 -> 接口回调（HTTP/HTTPS）**；
   - 回调地址填入步骤 1 的 `https://<域名>/api/tencent/events?token=<令牌>`；
   - 请求方式：`POST`，Content-Type：`application/json`（接收端原生兼容 **CloudEvents 1.0** 与 **云监控告警回调 JSON** 两种报文结构，并按 `event_id` 幂等去重）。

### 步骤 3：云监控告警回调接入（可选增强）

若同时希望接收主机宕机/异常指标告警事件：
1. 进入 **云监控 -> 告警配置 -> 通知模板 -> 新建通知模板**；
2. 在 **接口回调** 一栏填入同一回调地址 `https://<域名>/api/tencent/events?token=<令牌>`；
3. 接收端会自动识别 `sessionId`、`alarmStatus`（`1` 触发异常、`0` 恢复）、`alarmObjInfo.dimensions.unInstanceId`、`firstOccurTime`、`recoverTime`，自动落库 `instance_event` 并在 `alarmStatus=1` 时触发待办告警。

---

## 三、10 分钟轻量实例重启实测与延迟采样表

启用 EventBridge 回调后，请选用测试环境轻量实例（如 `thewake-test` / `101.42.10.177`）执行 3 次重启实测，验证 5 分钟内状态变化可见并记录回调延迟：

1. 在腾讯云轻量控制台对该测试实例执行 **重启**（或先关机再开机）。
2. 打开 CMDB **「数据流台账 -> 实例生命周期与状态变更事件」**（或调用 `GET /api/ledger/events`），核对 `occur_time`（事件产生时间）与 `received_time`（CMDB 接收时间）。
3. 记录 3 次实测样本：

| 样本序号 | 测试实例 ID | 执行动作 | 事件产生时间 (`occur_time`) | 回调到达时间 (`received_time`) | 延迟秒数 | 是否命中 Webhook |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 样本 1 | `lhins-________` | 重启 / 关机开机 | | | | 是 / 否 |
| 样本 2 | `lhins-________` | 重启 / 关机开机 | | | | 是 / 否 |
| 样本 3 | `lhins-________` | 重启 / 关机开机 | | | | 是 / 否 |

4. **判定与切换准则**：
   - 若轻量实例事件在当前地域未实际推送到达，**保持 `ENABLE_EVENT_FALLBACK=true` 开启**（建议即使 Webhook 调通也长期保留 `ENABLE_EVENT_FALLBACK=true` 作为双重保障，因为两路事件 ID 空间独立且状态更新完全幂等）。

---

## 四、实例退租销毁前强制运维流程（A7.4 交接铁律）

腾讯云云监控对已销毁实例调用 `GetMonitorData` 会直接返回 `instance has been destroyed`，无法事后补拉历史监控曲线。因此：

> **任何在用 CVM 或 Lighthouse 实例在控制台执行“退订 / 销毁”操作前，运维人员必须先确认 CMDB 当日已完成指标轮询同步，并导出/备份该实例的历史监控归档快照，随后方可销毁实例。**
