# 参与贡献（`codex-provider-runtime`）

欢迎提交 Issue 和 Pull Request！贡献代码或文档时请遵守以下核心原则：

1. **零常驻转发守护进程**：保护单机零守护进程体验，以及「永不向 AGY/Claude 内部服务注入消息」的安全底线。
2. **严格向后兼容**：多机与共享总线均为可选扩展，不得破坏单机默认命令与目录布局。
3. **三端跨平台兼容**：保持 Linux / macOS / Windows（Python 3.11+）一致可用，避免写死 POSIX 专属路径或依赖本地代码页。
4. **安全优先**：不绕过 SSH 主机密钥校验，不向远端 shell 拼接用户正文，不在代码或文档中暴露私有凭据。

## 本地开发与测试

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[test]"
.venv/bin/pytest -q tests/test_config.py tests/test_mail.py tests/test_inbox_and_multi_wait.py tests/test_tasks.py tests/test_transport.py tests/test_install.py tests/test_multi_node.py
```

- 修改 `scripts/install.py` 或 `docs/` 时，请确认 `tests/test_install.py` 全部通过。
- 保持 `skills/*/SKILL.md` 精炼低 Token；详细的配置、排障与协议细节统一沉淀到 `docs/` 供 Agent 按需查阅。
