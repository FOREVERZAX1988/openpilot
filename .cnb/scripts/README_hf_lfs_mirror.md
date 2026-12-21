# HF → CNB LFS 全量同步

`sync_hf_lfs_to_cnb.py` 把 HuggingFace 上 `sunnypilot/sunnypilot-lfs` 的**全部** LFS 对象镜像到我们自己的 CNB LFS 仓库。

## 为什么需要它

`sync_lfs_to_cnb.sh` 只同步 master HEAD 引用到的对象（约 300 个）。一旦要 checkout 历史提交、或者 CI/子模块引用了 HEAD 之外的对象，就必须回 HuggingFace 拉 —— 而国内链路访问 huggingface.co 极慢甚至不通。

本脚本把 HF 整个 LFS 库搬进 CNB，让 CNB 成为完整、自给自足的 LFS 镜像。

## 快速开始

```bash
# 先看要同步什么，不上传
python .cnb/scripts/sync_hf_lfs_to_cnb.py --list-only

# 正式同步（推荐 4~8 并发）
python .cnb/scripts/sync_hf_lfs_to_cnb.py --workers 6

# 每上传一个对象都回读校验（慢，但最保险）
python .cnb/scripts/sync_hf_lfs_to_cnb.py --workers 6 --verify
```

中断了直接重跑同一条命令即可，**已下载的半截文件会续传**，已上传的对象会跳过。

## 凭据

按以下顺序自动获取 CNB 凭据，都不需要额外配置：

1. `--cnb-token` 参数
2. `CNB_TOKEN` 环境变量
3. `git credential fill`（Windows 的 Git Credential Manager 直接支持）

Token 不会写入磁盘、不会打印到日志。

## 常用参数

| 参数 | 说明 |
|------|------|
| `--list-only` | 只统计差异，不上传 |
| `--workers N` | 并发下载+上传线程数，默认 4 |
| `--verify` | 每个对象上传后从 CNB 回读比对字节 |
| `--include <oid前缀,...>` | 只同步指定对象（调试用） |
| `--limit N` | 上传 N 个后停止 |
| `--hf-endpoint <url>` | HF 地址，默认 `https://huggingface.co` |
| `--cnb-repo <path>` | CNB 仓库，默认 `mouxancnb/openpilot` |
| `--cache-dir <path>` | 缓存/续传目录，默认 `~/.cache/openpilot-lfs-mirror` |

## 实测数据（2026-12-19，国内链路）

| 项目 | 数值 |
|------|------|
| HF 对象总数 | 6827 个 / 34.60 GiB |
| CNB 已有 | 2658 个 |
| 待同步 | 4169 个 / 14.58 GiB |
| HF 单路下载 | ~0.17 MiB/s |
| CNB 单路上传 | ~0.17 MiB/s |
| CNB 6 路并发上传 | 0.285 MiB/s（提升约 1.7 倍） |
| 枚举耗时 | ~4 分钟（已缓存到磁盘，二次运行 ~40 秒） |

**按当前速度，剩余 14.58 GiB 大约需要 12~15 小时。** 建议挂后台跑：

```bash
# Git Bash
nohup python .cnb/scripts/sync_hf_lfs_to_cnb.py --workers 6 > /tmp/lfs-sync.log 2>&1 &
```

## 几个关键实现细节

- **CNB 请求不走代理。** 之前 1.3 GB 的 PUT 经本地代理会 `i/o timeout`，直连稳定。HuggingFace 则保留走代理。
- **CNB 只支持 basic 传输**（`tus` 返回 401），每个对象就是一次 PUT。
- **hf-mirror.com 不能加速 LFS 实体。** 它的 `resolve/` 和 `.git/info/lfs/objects/` 都会 308 跳回 huggingface.co；`--hf-endpoint` 仍可指定它用于元数据接口，但对象字节仍走 HF CDN。
- **断点续传**：未完成的下载留在 `<cache-dir>/parts/<oid>.part`，重跑时用 Range 请求续传。
- **每个对象都会做 sha256 校验**，内容与 OID 不符会丢弃重下。
