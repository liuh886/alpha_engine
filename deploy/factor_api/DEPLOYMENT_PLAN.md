# Factor Results API v1 — 私有部署方案（供 Owner 选择，尚未执行）

> 2026-12-23 · 仅方案，不含任何已创建的云资源、域名、密钥或生产变更。
> 约束：`research_only=true`、`trade_ready=false`；只服务本人私有调用；不做第三方分发；
> 不新增常驻调度/第二数据库；采集与批处理仍在既有 GitHub Actions / 受治理环境。

## 1. 推荐方案（Primary）：私有对象存储 + 常驻私有主机 + 既有 Actions 批发布

适合：研究者电脑会关机，但授权客户端需要持续只读因子结果；单操作者、低频日更、私有访问。

```
GitHub Actions（既有选池刷新成功后的受限步骤）
   scripts.build_factor_results_daily --storage s3-env
        │  写入：immutable payload/manifest/receipt/pointer/failure + 条件写
        ▼
私有 S3 兼容对象存储（建议开启版本控制/Object Lock；禁止公共读）
  bucket: alpha-engine-private-factor-results（仅私有）
  prefix: factor_results/v1/
        │  只读身份（API 账号仅 Get/List；无 Put/Delete）
        ▼
私有 Linux 主机（小型 VPS / 现有常驻内网主机；不暴露公网端口）
  systemd: alpha-factor-api.service（127.0.0.1:8765）
  scripts.serve_factor_api（纯标准库 ASGI HTTP，无 pandas/Qlib/凭证）
  auth_policy.json（0600，外部文件；每次请求重载，撤销立即生效）
        │  loopback 或 Tailscale/Cloudflare Tunnel/内网反向代理 + TLS
        ▼
本人授权客户端（本机/笔记本）→ Bearer Token（Authorization 头）
```

**为什么推荐**
- 彻底消除“研究电脑关机停服/停更”：API 在常驻主机；批处理在 GitHub Actions；
  研究电脑只作为开发与证据审核终端。
- 读写分离清晰：GitHub Actions 写权限只到私有对象前缀；API 进程只读凭据；
  API 进程没有任何行情 SDK、研究凭据或策略持仓读取权限；因子权限独立于
  Supabase 策略操作表/RLS。
- 保留既有安全边界：只读静态 Console、Supabase 私有运行态、Pages 公开历史
  均不改；因子 API 仅私有网络/私有主机。
- 不新增第二数据库：对象存储即不可变快照存储；内存在进程内仅做鉴权/限流状态。

### 选型建议

| 组件 | 首选 | 备选 | 说明 |
| --- | --- | --- | --- |
| 对象存储 | AWS S3（支持条件写 `If-None-Match`）或已验证条件写的 R2/B2 | 私有主机本地磁盘（仅单机，需自备份） | `S3ObjectBackend` 依赖条件写；上线前必须验证 `put_object(IfNoneMatch="*")` 行为；开启版本控制、SSE、Block Public Access、生命周期仅保留必要历史 |
| 常驻主机 | 小型私有 VPS（2 vCPU/2–4GB 足够）或现有内网常驻主机 | Fly.io 私有网络容器（不公开公网端口） | Python 3.12 + 虚拟环境；systemd 模板已提供；禁止直接公网绑定 |
| 接入 | Tailscale/Cloudflare Tunnel/现有内网反向代理 + TLS + IP allowlist | VPN | 不新建公网 UI；证书自动续期；仅 443；无入站 8765 |
| 认证 | `factor_api_auth_policy_v1` 独立令牌 + 受众 `owner_private` | 网关 OIDC（如已有）叠加 | 令牌只放 Authorization 头，不进 URL/日志；撤销=改策略文件或设 revoked=true |
| 监控 | 外部 `/health` + 每日带令牌检查 `latest` 的 `freshness` | 现有监控告警 | 健康检查与因子新鲜度分离；stale 告警不计为服务宕机 |
| 备份/恢复 | 对象存储版本控制 + 跨区域/异地副本（可选） | 本机只读快照 | 恢复后按 SHA 校验；回滚用 `rollback_factor_latest` 并保留审计 |

**大致成本**：对象存储 < 1–2 美元/月（87 只股票日快照很小）；小型 VPS 约 5–15 美元/月；
TLS/隧道可用既有资源。无需 GPU。

## 2. 备选方案（Alternate）：全托管容器 + 私有对象存储

如果不想维护 VPS：
- 将同一 Python ASGI 应用（`src.factor_api.app:create_app`，使用
  `scripts/serve_factor_api.py` 或任意 ASGI 容器启动器）做成最小容器，部署到
  Fly.io 私有网络 / Cloud Run + IAP / 私有 K8s，均不公开匿名访问；
- 仍由 GitHub Actions 写私有 S3 兼容对象存储，容器只挂只读凭据与只读策略文件；
- 仅当已有该平台运维经验时选此方案；会引入容器镜像/平台账号新面，短期不如
  VPS + systemd 简单。

**不推荐**：把因子 API 放到 GitHub Pages（只读静态，无运行时鉴权）、部署到
Supabase 策略操作表（权限耦合，任务书禁止复用策略持仓权限）、或在公网直接
绑定 8765（无 TLS/网关）。

## 3. 实施清单（Owner 授权后按序执行）

### 阶段 0：Owner 决策与前置确认
- [ ] 确认方案（Primary/Alternate）、主机与域名/隧道、预算归属。
- [ ] 确认不进行第三方分发（当前 allowlist 仅 `owner_private`）。
- [ ] 确认选池日更入口：修改既有选池刷新 workflow（工作流收敛后预算为 16/16，不能新增 workflow）。
- [ ] 确认数据源再分发/使用条款：对象存储只存描述性结果快照，不存原始行情，
      但生产发布前仍按任务书逐项确认许可与受众。

### 阶段 1：私有存储与凭据
- [ ] 创建私有 bucket（关闭公共访问、开启版本控制/SSE/审计日志）。
- [ ] 创建两套最小权限身份：
  - **publisher**：仅允许写 `factor_results/v1/*`（含条件写）；不读策略库/研究凭据；
  - **api-reader**：仅只读 `factor_results/v1/*`；不能写/删。
- [ ] 把 publisher 凭据配置为 GitHub Actions 环境级 secret（不要写进仓库/日志）。
- [ ] 在私有主机创建只读凭据文件（0600，运行用户独占）；设置对象存储端点/区域。
- [ ] 验证条件写：重复写入同一 key 必须失败且不覆盖；旧任务写指针不能回退。

### 阶段 2：API 主机
- [ ] 创建专用系统用户 `alpha-factor-api`（无登录 shell；与批处理/开发用户分离）。
- [ ] 安装 Python 3.12 与冻结依赖（仅 `uv sync --frozen` 或最小 venv；API 路径无需研究依赖）。
- [ ] 放置 `configs/factor_api/*`、`docs/api/*` 与 `scripts/serve_factor_api.py`；
      策略文件放 `/etc/alpha-factor-api/auth_policy.json`（0600）。
- [ ] 生成 token（`getpass` + SHA-256，不落 shell history）；把 hash 写入策略文件；
      令牌放本人密码管理器/环境变量，不入 Git/URL。
- [ ] 安装 systemd 模板并设置只读环境：
      `--storage s3-env --store-root /var/lib/alpha-factor-results`
      （bound 127.0.0.1；`ProtectSystem=strict`、`ReadOnlyPaths`、无写权限）。
- [ ] 仅通过 TLS 反向代理/Tailscale 暴露；健康检查 `/health` 与因子新鲜度分离。
- [ ] 防火墙：8765 只监听 loopback；公网只开 443（若需要）。

### 阶段 3：首次发布与既有工作流接入
- [ ] 手动运行一次受治理历史回填（先用真实 2026-11-19 cutoff 生成，再按最新
      provider cutoff 生成）；检查 `snapshot_id/revision/coverage/evidence_status`。
- [ ] 在既有选池刷新 workflow **成功步骤之后**加入受限步骤（不新增 workflow）：
      ```yaml
      - name: Publish private factor results (bounded batch)
        env:
          FACTOR_API_S3_BUCKET: ${{ secrets.FACTOR_API_S3_BUCKET }}
          FACTOR_API_S3_PREFIX: factor_results/v1
          # publisher 凭据仅通过环境/角色注入，不出现在日志
        run: >-
          uv run --frozen python -m scripts.build_factor_results_daily
          --storage s3-env --schedule configs/factor_api/market_schedule.json
      ```
      先以 PR 审查工作流改动与预算（工作流收敛后预算为 16/16，且本步骤只修改既有
      `formal-backtest-refresh.yml`，不新增 workflow，仍符合预算）。
- [ ] 确认 `research_protocol_v1` 不适用于日更（日更只发布固定版本，不搜索/训练）。

### 阶段 4：验收与演练（远端授权后）
- [ ] 外部独立客户端（非研究环境/另一设备）调用 4 个 GET 接口，记录延迟、包体、
      HTTP 状态、`Cache-Control: private, no-store`。
- [ ] 开发机关机期间至少 **2 个应更新交易日**自动推进：核对 `deployment` 无依赖
      开发机、对象存储指针随时间前进、每日 `freshness` 正常。
- [ ] 失败演练：断网/缺数据 → 失败回执 + 旧指针保留；API 返回 `503 stale`
      带实际/应发布日期，无数值；恢复后自动 fresh。
- [ ] 摘要破坏演练：篡改对象 → `503 integrity_error`；从版本化备份恢复精确字节
      → 200；指针不回退。
- [ ] 撤销演练：策略文件撤销 token/受众 → 下一次请求 `403` 且零存储读取；
      恢复策略 → 200；全程无令牌日志。
- [ ] 回滚演练：`rollback_factor_latest` 指向已验证旧版 → 审计记录存在；请求
      按当前时间重新判定 stale/fresh。
- [ ] 监控告警：健康检查失败与因子 stale 分开告警；每日/每次发布记录回执。

## 4. 安全与权限矩阵

| 资产 | Research/Dev | Batch publisher | API runtime | 授权客户端 |
| --- | --- | --- | --- | --- |
| 因子定义/回执/允许清单（Git） | 读写（研究流程） | 只读 | 只读 | 只读公开元数据（无凭据） |
| 私有对象存储快照/指针 | 不可写 | 仅写允许前缀 | **只读** | 不可直接访问 |
| 研究数据/策略持有账本/Supabase | 现有研究权限 | 不读取 | **不读取** | 不通过因子 API 读取 |
| 因子 API 令牌 | 不提交 | 不持有 | 仅校验 hash | 持有本人 token（环境变量） |
| 日志 | 无令牌 | 不打印凭据 | 不记录 Authorization/查询令牌 | — |

## 5. 明确未验证 / 待授权

- 本方案未创建任何远端主机、bucket、TLS、隧道、DNS、密钥或 workflow 改动。
- `S3ObjectBackend` 已通过本地 fake client 单测，但**未对真实 S3/R2/B2 做条件写/
  版本化/只读 IAM 实测**；上线前必须做。
- 卸载的开发机关机期间 2 日自动推进、外部独立客户端实测、远端撤权/回滚演练
  均未执行；完成前只报告“本地/预发布通过”。
- 第三方分发未授权；任何对外共享前须完成来源许可、受众、撤销、配额审查。
