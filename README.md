# ffcalc — GA100 CMP 170HX 熔丝解锁预计算工具

> English: [README_en.md](README_en.md)（章节与本文件一一对应；烧写规程的英文版见 [docs/BURNING_en.md](docs/BURNING_en.md)）

[kate-land GA100 VFI 研究](https://blog.kate.land/posts/using-voltage-glitching-to-unlock-the-a100/)的离线辅助实现：只读采集、潜力分析、烧写计划生成、回放核验，以及可选的断言式烧写执行。纯 Python 标准库，采集端附加一个自卸载的内核探测模块；与 cmpunlocker 无代码依赖。

> **熔丝烧写物理不可逆，错误目标值最坏导致整卡报废。** 计划、核验与烧写的每一道断言都必须真实成立；数据须交叉核对（`verify` / `sim` / 外部读行工具 / 另一张已知好卡），任一不符即停止。烧写执行的风险由操作者承担。

> **核心与存储堆严格遵守出厂屏蔽值**：`*_disable` 只许在 `*_defective` 之上加，不许往下清。开出厂标为坏的模块得不到算力与显存，实测得到的是 GSP 起不来，外加熔丝宏停在半完成状态（`docs/BURNING.md` §13）。

## 依赖

- Python ≥ 3.6（分析端可完全离线）
- 采集端（Linux）：`gcc` / `make` / 与运行内核匹配的 `linux-headers`、`sudo`、已加载 nvidia 驱动的机器（`nvidia-smi` 用于关联 UUID，缺失时退化为按 fingerprint 认卡）

## 子命令

| 命令 | 作用 |
|---|---|
| `scan --dir collected [--outdir cards --plans plans] [--no-mig] [--a100]` | 全表潜力分析 + 按 UUID 保存 dump 与计划；FF 行未知时不出计划（rc=1） |
| `report dump.json` | 单卡分析：硬行天花板、潜力、媒体引擎/MIG、运行时状态、熔丝身份 |
| `gen dump.json -o plan.json [--ffrows ffrows.txt] [--no-mig] [--a100] [--only …] [--skip …] [--set k=v]` | 生成 FF 烧写记录（自动 16-bit 块合并）；FF 记录未读时拒绝出计划（rc=2，不写文件） |
| `sim dump.json plan.json [--ffrows ffrows.txt]` | 逐字段回放核对 |
| `verify <plan> --dir collected [--ffrows ffrows.txt] \| --dump dump.json` | UUID / fingerprint / 回放 核验 |
| `mergeff dump.json ffrows.txt` | 合并外部读出的 FF 行并报告覆盖是否完整 |
| `defmap dump.json... [--pin [卡:]字段=HEX] [--keys 字段]` | 从快照重新推导 `*_DEFECTIVE` 在出厂硬行（0–221）中的位置，并证明 `*_disable` 不在那里（纯计算，不碰卡；需含出厂行的快照） |
| `rir 0x… ×8 \| --file 文件` | 解码外部读出的 RIR 宏并统计空槽（纯计算：本仓库不读也不烧 RIR） |
| `burntool status --bdf …` | 写窗口判据（只读） |
| `burntool burn plan.json --dump dump.json --bdf … [--rows 315] [--force] [--yes] [--allow-incomplete]` | 断言式烧写（`docs/BURNING.md` §5） |
| `burntool swiff plan.json [--dump …] [--rows …]` | 把计划记录作为易失 IFF 熔丝应用于本次启动，冷启动即撤销（`docs/BURNING.md` §6；实测在本台架的卡上不生效） |

常用参数：`--set fbp_disable=0x840` 指定目标值（值的文法与快照一致：`0x` 前缀是十六进制，裸数是十进制，坏值 `FAIL` 而不是 traceback）；`--only` / `--skip` 过滤字段（四个 FB 字段是一个判断的四种写法，要动就一起给：`--only fbp_disable,fbpa_disable,fbio_disable,rop_l2_disable`，只给 `fbp_disable` 的计划会被拒绝）；三个参数都接受家族名，`tpc_reconfig` 指的是那八个 per-GPC RECONFIG 字段（`docs/BURNING.md` §14）；`--no-mig` 把媒体引擎三位退回出厂态；`--allow-hard-floor` 允许目标值低于出厂缺陷底线（默认拒绝，见「硬行与 RIR」）。

## 计划范围

默认范围（不加参数）已放出该卡的全部算力、拿到 Gen4、解锁媒体引擎、解除八个计算块速率档，并清掉本卡 chain1 里 fused 的 per-GPC RECONFIG 位：

| 范围 | 字段 | 结果 | 代价 |
|---|---|---|---|
| 默认 | `fbp/fbio/fbpa/gpc/tpc/pes/rop_l2/nvlink/sys_pipe` + PCIe Gen3/4 + 三个媒体引擎 floorsweep 位段 + `rate_select` + `tpc_reconfig` | 80 GiB + 全 SM + NVLink + Gen4 + 5 × NVDEC / NVJPG0 / OFA0 + MIG `8g/4g/2g/1g`，计算块速率档与 RECONFIG 抵消都不再依赖主机侧那次易失写入，卡仍为 `CMP 170HX`（"全 SM"的含义与三块 die 的实测余量见下文"硬行与 RIR"） | 获得全功能 |
| `--no-mig` | 从默认里去掉媒体引擎那三位 | 媒体引擎保持出厂关闭，MIG 仍是单一 `1g`；其余照旧 | — |
| `--mig` | 与默认完全相同（把三位显式写出来而已） | 同默认 | 老脚本与手写命令行仍可给 |
| `--skip rate_select` / `--skip tpc_reconfig` | 从默认里去掉速率那两条 / RECONFIG 那一族 | 卡今天的速度不变、SM 数也不变，因为主机侧每启动写的那两个覆盖还在；但这份依赖继续存在——没有解锁程序的启动，或门槛不匹配的 devId，就回到 1/32 算力 / 少几颗 SM（`docs/BURNING.md` §8、§14） | — |
| `--a100` | 默认范围 + 熔丝 device id 两半 + `MAGIC_BITS_D` 整字 | 卡自称 A100；身份之外什么都不额外带。 | 一次侵入式 vBIOS 刷写；平台需 128 GB MMIO 窗口（BAR1 大小是一组离散档位；平台支持 BAR1 协商时可下降到平台支持的最大值，主机也支持协商时还可更小）；POST 失败只能离线刷 SPI； |

媒体引擎三位现在是默认的一部分（`--mig` 只是把它显式写出来，`--no-mig` 才退出）。改默认的理由只有两条，且都是本机量出来的：收益已验证（5 路 NVDEC 硬件解码、NVJPG0、OFA0、MIG 多实例），而代价在同一轮里更便宜——与能力记录同轮时这些位搭在正被重写的块里，通常只多 1 行，事后再补是 3 行（两张已解锁卡实测），少一轮也就少一次进出写窗口。

八个计算块速率档与 per-GPC RECONFIG 也在默认范围里，理由与媒体引擎不同：它们不是新增能力，而是同一件事的另一半——主机侧解锁程序每启动写 `feat_ovr_sm_spd_0/1` 与 `SM_RECONFIG_OVR` 来盖住这两处 fused 状态，而那两步的前提是 PCI device id 读到 `0x20C2`/`0x2082`。也就是说这张卡今天能跑满速、能满 SM，是主机侧解锁程序每启动改写这些熔丝状态；记录烧下去得到的是"不再依赖那一步"这个状态本身，与是否换身份无关（`docs/BURNING.md` §8、§14）。

`--no-mig` 与 `--a100` 互不相干，先后无关：引擎位在 chain1，`--a100` 带的身份字与能力字都在 chain2，两边不重叠，因此合成一份计划不会互相改写。默认带的 RECONFIG 记录也在 chain1，但落在 `blk24..28`，与媒体引擎那几个块不重叠；计划按链再按块排序，于是它们排在 chain2 的身份记录之前——这个先后是有内容的，见 `docs/BURNING.md` §14。

## 使用流程

### 1. 采集与分析

```sh
git clone <repo> && cd ffcalc
sudo bash scripts/ffscan.sh              # 默认范围（含媒体引擎解锁）
sudo bash scripts/ffscan.sh --no-mig     # 媒体引擎保持出厂关闭
sudo bash scripts/ffscan.sh --a100       # 追加身份改写（--no-magic-d 只改 devid）
```

脚本构建 `ffprobe.ko`，对每张 CMP 170HX（device `0x20c2`；已改写身份的为 `0x20b5`，两种都识别）读取 130 个寄存器，并按 `CMD_READ` 读出全部 512 物理熔丝行（只写 `FUSEADDR`/`FUSECTRL`；控制器非 IDLE 则中止并如实报 partial），随后关联 UUID 并出表。读表 2026-12-03 起含 per-GPC 的 `RECONFIG(0x820788+gpc*4)` / `RECONFIG_OVR(0x820a40+gpc*4)` / `0x820838+gpc*4` 三族（`docs/BURNING.md` §14）；这之前采的快照没有那三族读数，工具对它们一律报"未读"而不是按 0 处理，重采之后才会出 RECONFIG 的判定与记录：

```
card UUID                                BDF           FB now->max    SM  FP         plan
GPU-38bbb4b3-…-0cce33417b95              0000:05:00.0  80->80 GiB    124 fc497d01…  plans/38bbb4b3-….burn.json (0 records)
```

| 列 | 含义 |
|---|---|
| `FB now->max` | 当前显存 → 硬件潜力。两者相等且等于出厂值表示该卡已被物理缺陷封顶，烧写无收益 |
| `SM` | 按 defective 底线可放出的 SM 数 |
| `FP` | 全部 `*_DEFECTIVE` 字与 SBFE 位的 sha256 前 16 位。物理缺陷不随烧写/重启变化；同批次卡的烧前指纹可能与另一张卡的烧后指纹相同，因此认卡与对计划以 UUID 为准 |
| `plan` | 该卡计划；`SKIPPED (FF rows not read)` 表示 FF 行未读全，工具拒绝出计划（见「FF 行读取不可用时的处置」） |

### 2. 计划文件

`plans/<uuid>.burn.json` 是烧写方唯一需要读的文件，每条记录对应一行物理熔丝：

```json
"burn": [ { "row": 297, "record": "0x80070141", "chain": 1, "block": 5,
            "old": "0x9867", "new": "0x8007", "fields": ["fbio_disable"] } ]
```

| 字段 | 含义 |
|---|---|
| `row` | 目标行号，必在 FF 池 222–487 内；计划自动排在该卡最后一条已烧行之后 |
| `record` | 烧入的 32-bit 值，编码见「FF 记录格式」 |
| `chain` / `block` | 记录的可读拆解 |
| `old` → `new` | 该 16-bit 块由真实 FF 快照回放出的当前值 → 烧后有效值；相邻字段的块合并为一条记录 |
| `fields` | 该记录在该块内真正改动了哪些 option word 的位，即烧它的理由 |

顶层另有 `uuid` / `fingerprint`（计划身份）、`targets`（各 option word 目标值）、`analysis`（FB/SM 潜力、`analysis.media` 媒体引擎与 MIG——默认计划就带，`--no-mig` 时其中 `planned` 为假——`analysis.hard` 硬行天花板，以及 `analysis.reconfig` 那条 TPC 等式的四项与派生记录：本计划带这几条时它按本计划实际带的记录收窄，记录值与 `burn` 一致；一条不带时给的是本卡能论证的完整读表，§14）、`warnings`。

`cards/<uuid>.json` 是完整快照，计划由它推出：

| 字段 | 含义 |
|---|---|
| `uuid` / `fingerprint` / `bdf` | 卡的身份（槽位号会变，UUID 不变） |
| `sku` | `8gb` / `10gb`，决定每个 FBP 的折算容量 |
| `ff_rows` | 全部 512 行快照（0–221 出厂 OTP、222–487 FF、488–507 IFF）；未烧行值为 0。计划的存在性与正确性完全依赖该字段覆盖完整。行号键落盘为 3 位补零十进制 `"000"`–`"511"`（落盘 JSON 按字典序排键，补零后字典序即行号序，逐行核对时顺序不误导；老的不补零键与 `0x` 键照常可读，同一行两种拼法值不同则拒绝，下次 `mergeff` 就地补零）；值支持 `"0x0fe805c1"` 与 `267006913` 两种写法（裸数字含前导零一律按十进制），读取统一经 `ffcalc/dump.py` 归一化；新写入统一为 `0x%08x` |
| `option_words` | 当前有效值（`status` 优先于 `fused`，含 `*_defective` 底线）；`xxx__fused` 表示二者不一致 |
| `info` | 只读状态字：熔丝宏（`crc_status`、`efp_status`、`dis_program`、`dsov_status`、`fuse_debugctrl`、`fuse_debugctrl_plm`、`priv_mask`、`plm_fuse_wdata`、`wdata_wr_secure`、`iff_record`、`en_sw_override`）、feature-override 岛（`feat_ovr_*`、`feat_readout_1`）、融合速率档（`ss_*`）、ECC（`opt_ecc_en`、`ecc_ctrl`）、显存几何（`fbpa_cfg1`、`mmu_lmr`、`cstatus_ramamount`）、板级（`gfw_boot`、`opt_pcie_lane_*`、`hbm_pll_*`）、媒体引擎 `OPT_*`/`STATUS_OPT_*` 对、每 GPC 的 TPC 四项（`tpc_reconfig_gpcN` = `0x820788+gpc*4`、`tpc_reconfig_ovr_gpcN` = `0x820a40+gpc*4`、`tpc_latch_gpcN` = `0x820838+gpc*4`，§14）。地址表里也有本仓库一次都没读到过的地址（那一族的位段出自外部读数）：BAR0 未实现处读回 `0xBADFxxxx`，快照原样保存，消费端一律按"未读"处理而不是当一个值 |
| `read_only` | 本次采集是否零写入（执行过 `CMD_READ` 则为 false） |

`collected/` 为原始留档：`bar0map.tsv`（BDF、BAR0 物理基址、UUID）、`probe_<bdf>.txt`（dmesg 摘录，`FFPROBE <名字> <地址> <值>`；`ffrow.<n>` 即第 n 行，`ffrow_error` 表示读行中止）、`kprobe/`（模块源码与产物）。这些与 `cards/`、`plans/` 都是运行产物，不提交。

### 3. 烧写前核验

```sh
python -m ffcalc verify plans/<uuid>.burn.json --dir collected
```

现场重新采集后拒绝四种情况：无此 UUID 的卡；UUID 对而 fingerprint 不对；FF 行读不全；回放不通过（目标行已被占、`old` 不符、烧后达不到目标值）。输出 `OK` 且 rc=0 才可烧。

### 4. 烧写

```sh
python3 -m ffcalc.burntool status --bdf 0000:05:00.0
python3 -m ffcalc.burntool burn   plans/<uuid>.burn.json --dump cards/<uuid>.json \
    --bdf 0000:05:00.0 --rows 315      # 先试烧一行
python3 -m ffcalc.burntool burn   plans/<uuid>.burn.json --dump cards/<uuid>.json \
    --bdf 0000:05:00.0                  # 再上全量
```

卡必须处于烧写窗口（`docs/BURNING.md` §4）。执行顺序与断言见 §5；控制器锁死的处置见 §7。可用 `burntool swiff` 先在 IFF 窗口里预演同一份计划，冷启动撤销，不消耗熔丝（§6）。

### 5. 冷启动闭环

断电重启（FF 只在开机沿重新解析）→ 重跑 `sudo bash scripts/ffscan.sh`：defective 指纹必须不变（SBFE 位翻为 1 属预期），`FB now->max` 与 plan 反映烧后状态，已烧字段消失、剩余记录行号后移。每轮烧写后旧计划作废。

## 熔丝与运行时状态

FF 记录决定资源集合（可用 FBP/GPC/TPC/PES/ROP-L2、NVLink、SYS_PIPE、媒体引擎、PCIe 代际、熔丝 device id）。计算速率档、ECC 开关、显存几何映射不由 FF 池承载，而是每次启动由主机侧解锁程序写入的易失寄存器，断电或驱动内 FLR 后回到出厂值。两层互不蕴含：本仓库的卡 `OPT_ECC_EN` 熔丝为 0，而 `ECC_CTRL` 在本启动报使能；速率选择字仍是出厂值，而计算块不节流。

`report` 的 `[Runtime state (BAR0, this boot)]` 段输出后者，实测读数与逐条解释见 `docs/BURNING.md` §8。快照缺字时该项显示 `not read`，不以 0 填充。TPC 那一侧还有一层不属于这两层的（那条 `STATUS = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~OVR)` 等式），`report` 用 `[RECONFIG]` 段单独打印该卡的四项读数与派生记录，见 `docs/BURNING.md` §14。

## 硬行与 RIR（容量天花板的另一半）

`*_DISABLE` 在 FF 池里，可以烧；`*_DEFECTIVE` 在出厂硬行（行 0–221）里，FF 记录寻不到它——记录编码的是 `(chain, block)`，而任何 `(chain, block)` 都落不到硬行上。所以显存潜力有两个不同的数：硅片允许的（由 `fbp_defective` 决定，烧写改不了）和改 FF 记录还能放出的（当前 `fbp_disable` 与 `fbp_defective` 的差）。`report` 的 `[Hard rows]` 段把两者分开打印，`analysis.hard` 里带同一份数据。

- **位置由 `defmap` 从快照重算**，不是抄来的：把行 0–221 按冗余对取偶数行拼成 111 个字、3552 位的定宽位串，穷举每个偏移，要求每张卡的影子读数都等于它的 option word。三张卡（`fbp_defective` 分别 `0x840`/`0x840`/`0x2d`，其余 defective 字段也各不相同）解出的 `fbp_defective` 唯一落在 `row26 bit16..27`，`pes_defective` 唯一落在 `row34 bit20..row36 bit11`（跨字：只在拼平成串后才解得出），`tpc_gpc2/4/5` 各一个偏移；`gpc`/`tpc_gpc7` 与 `fbpa`/`fbio`/`rop_l2` 分别互为别名（现有样本分不开，`defmap` 如实报 alias 而不是强行择一）。只有一张卡时它报"未被判别"而不是重复表里的答案：一块 die 上模式不重复只是该 die 的特性，不构成证据。
- **反向证据同样重要**：`--pin 38bbb:fbp_disable=0x852` 声明"这块 die 在生命里某刻该字段读过 0x852"（烧前值）。硬行是静态的，同一 die 不可能在同一偏移读出两个值 ⇒ 候选归零，即该字段不在硬行。三张卡的 `*_disable` 都是这个结果，这解释了为什么烧 `fbp_disable` 从不改动 defective 掩码。`--keys fbp_disable,pes_disable` 可以在不给 `--pin` 的情况下把这类字段单独打出来——但要知道自己在看什么：出厂态 `disable == defective`，两张烧过的卡也已落到 defective 集合，所以不带 pin 时 `fbp_disable` 的唯一候选就是 `fbp_defective` 那个窗口，`defmap` 会写明"这不是硬行字段，只是本批样本里两个字读起来一样"而不是把它当成对表的反驳。
- **行 26 是一个自洽性检查**：三块 die 的行 26 里每个置位的 bit 都能被表里已定位（或已列为别名）的位段解释——bit 0..7 是 `gpc_defective` 的别名之一（那块 GPC5 标为缺陷的卡在这里是 `0x20`）、bit 16..27 是 `fbp_defective`、bit 28..31 是那个 24 位成对掩码的低 4 位。源文档列为"含义未证"的 row26 bit28/29 就是这么来的：8 分区卡的 FBP0 标为缺陷 ⇒ 成对两位为 `11`，10 分区卡的 FBP0/1 都好 ⇒ 高半字为 0。别名候选里若某个窗口与已唯一定位的字段共用 bit，`defmap` 会单独标出来（两个 option word 不会读同一个熔丝位，所以那个候选最不可能），而不是把它和别的候选并列。
- **只含 option words 的快照不能判别**：`ffscan.sh FFROWS=0`（忙卡）写出的快照没有出厂行。这种快照不会被当成"全零阵列"（那会把"没读到"错报成"不在硬行里"），而是被排除并在表头点名；若整批都没有出厂行，`defmap` 直接 `FAIL`。
- **四个寄存器一份判断**：`fbp_defective` 是 12 位掩码，`fbpa`/`fbio`/`rop_l2_defective` 是 24 位、每个 FBP 占两位（FBP i = bit 2i、2i+1）。实测三张卡三者都折算回同一个 FBP 集合，故 `report` 用它做不依赖额外数据的快照自检；不等值时打印 `CROSS-CHECK FAILS`（`samples/blog_card_example.json` 的 fbio/rop_l2 就不是成对编码，该样本只能按 `fbp_defective` 读容量）。`*_disable` 四个 word 是同一个判断的可写侧（三块 die 出厂与烧写后都一致），`report` 一并自检：等值打印一句"标同一个集合"，不等打印 `CROSS-CHECK FAILS`，四个词没读全则打印未读哪几个并明确"未自检"（未自检不等于通过）；`gen` 只拒绝**由本轮造成**的不一致——一个 word 被改而其余三个没动，等于点亮一个 FB fabric 仍关着的分区——快照到手时就已经不自洽的只警告，因为没有 FF 记录能把别人留下的那个 word 改回去。
- **存储堆严格遵守屏蔽值**：`*_disable` 只能是 `*_defective` 的超集，方向唯一。FF 记录能往活分区上再加 disable，不能把 `*_defective` 标记的分区读成活的；清掉这些分区的 disable 位得不到显存，实测还会把熔丝宏带进半完成状态——每次上电都停在 `CMD_SENSE`，窗口作废且带内没有稳定退路（本卡恰好有一份能通过该步的低一档 vBIOS，属该卡个案且不可复现；`docs/BURNING.md` §13）。核心侧同理：`gpc`/`tpc`/`pes` 的 defective 位不是配额。
- **SM 侧现状（三块 die 实测）**：FF 记录能改的只有 `DISABLE & ~DEFECTIVE` 这一集合，三块 die 上它现在都是 0，也就是熔丝允许的 SM 上限已被现有记录全部放开（`GPU-38bbb4b3…` 124、`GPU-85b20be7…` 108；被 `gpc_defective`/`tpc_gpcN_defective` 挡住的部分改不动）。`GPU-b6b9f653…` 熔丝允许 124，实际可用 116：差的 8 颗是运行时寄存器（`0x820838+gpc*4` 一族）加的 disable，与熔丝无关，烧 FF 改变不了（`docs/BURNING.md` §12）。以上是"仍为 CMP 170HX、主机侧解锁程序在跑"这个前提下成立的说法：那条等式的第四项 `RECONFIG` 住在 chain1 `blk24..28`，本台架三块 die 出厂就把其中几字节烧成了 1，只是每次启动被主机侧写的 `OVR=0xff` 抵消着；任何没有那一步的启动（没跑解锁程序，或 devId 不在门槛内）这些位就从"被抵消"变成"生效"，所以默认计划就按卡自己的读数派生清它们的记录——换身份只是给这件事定了个日期（`docs/BURNING.md` §14）。
- **目标值清掉 defective 块的 disable 位不再出计划，而是 `REFUSED`（rc=2）**，`--allow-hard-floor` 显式放行。放行后的实测后果：`STATUS_OPT_FBP` 会跟随 `OPT_DISABLE`（影子寄存器不等于硅片还在），容量仍是硬天花板，且该卡 GSP-RM 起不来（`PTOP_GFW_BOOT=0x1`、`gsp_riscv_status=0`）。同一实验的完整往返（宏停在半完成、`CMD_SENSE` 每次必停、靠恰好可用的低一档 vBIOS 才拿回窗口、烧 5 条回退）见 `docs/BURNING.md` §13。潜力一律按 `target | defective` 折算（FB 与 SM 两侧都是），所以 `--set fbp_disable=0x0` 在 10 个可用 2 个标为缺陷的卡上报 80 GiB，不再报 96 GiB。
- **RIR 是唯一能盖住硬行的机制**：8 行 × 每行两条 16-bit 记录 = 16 槽，`rec = (abs_bit << 2) | (value << 1) | 1`，`abs_bit = 行*32 + 位`；记录把主阵列该位的**读数**替换成 value，双向都可以（把已烧成 1 的位读成 0 也行）。`rir` 命令只做纯解码。本 bench 的 8 GB SKU 卡由外部工具读出为 rows 0–6 全 `0xffffffff`、row7 `0xffff0923` ⇒ 16 槽全部耗尽（`0x0923` = 出厂在 `row18:bit8` 强制 1 的记录，与该卡 row18/row19 仅差 bit8 互为印证）。一个硬行位一条记录 ⇒ 这张卡的 64 GiB 天花板没有任何可写入口，与"我们不打算碰 RIR"是两条独立的理由。10 GB SKU 的槽位读数外部报告为全空，本 bench 未读过，故只按"可能但未证"记录。

## 媒体引擎与 MIG（默认解锁，`--no-mig` 跳过）

媒体引擎与 MIG 分片由 chain1（`TOP_FS`）的 floorsweep 位段控制，不是驱动按 `10de:20c2` 做的判断，也不是 VBIOS 锁。默认计划清除其中三个（`sys_pipe_disable` 也在默认计划里）：

| 字段 | 位置 | 出厂值 | 清除后 |
|---|---|---|---|
| `nvdec_disable` | chain1 `blk8[15:11]`（bit 139..143） | `0x1f` | 5 个硬件视频解码器（H264/HEVC/VP9/MPEG2/JPEG）。不含 AV1：GA100 的 NVDEC 无 AV1 块 |
| `nvjpg_ofa_disable_bit146` | chain1 `blk9[2]` | `1` | NVJPG0 与 OFA0 之一（见下） |
| `nvjpg_ofa_disable_bit371` | chain1 `blk23[3]` | `1` | 同上；该位夹在 `nvlink_disable[2:0]` 与 `sys_pipe_disable[11:4]` 之间，三字段合成一条记录 `0x000005c1` |
| `sys_pipe_disable`（默认已含） | chain1 `blk23[11:4]` | `0xfe` | 8 条 SYS_PIPE，即 `8g/4g/2g/1g(+me)` 全套 MIG profile |

- **只能靠烧熔丝**：`FUSE_EN_SW_OVERRIDE(0x820040)=0` 时 `CTRL_OPT_*`（`0x82080c` NVJPG / `0x820824` NVDEC / `0x820a30` SYS_PIPE）的易失写推不动 `STATUS_OPT_*`，在写窗口内直接写 `0x820378`、`0x8203a4`、`0x820824`、`0x82080c` 同样无效。这条覆盖路只对 floorsweep 位失效；feature-override 岛（`0x8238xx`，速率/ECC/几何）是另一套机制，每启动被主机侧解锁程序写入。
- **零缺陷证明**：这三个引擎无 `*_DEFECTIVE` 寄存器，硬件计算 `STATUS_OPT_* = OPT_DISABLE | OPT_DEFECTIVE`，故 `STATUS_OPT == OPT_DISABLE` 即无缺陷。实测两卡：`nvdec/status_nvdec = 0x1f/0x1f`、`nvjpg = 0x1/0x1`、`ofa = 0x1/0x1`、SYS_PIPE `0x8203a4/0x820e30 = 0` 且 `sys_pipe_defective = 0`。计划仅当快照读到相应 `OPT`+`STATUS` 对时才出行，缺字跳过并警告，`--set` 不能绕过。
- **行代价**：记录写整块，故取决于本轮是否本来重写该块。默认计划自己就是那一轮，实测 1 行（仅 `blk9` 新增）；能力记录已烧完、媒体位没烧的卡要 3 行（`blk8`/`blk9`/`blk23` 各一行）。`gen` 打印该卡本轮实测数字；`--no-mig` 时这些行根本不存在，日后想解锁就得付 3 行那一档。「默认就烧」正是取这个差价：同一批位，同轮做比后补便宜两行，且少一次进出写窗口。
- `bit146` 与 `bit371` 与 NVJPG/OFA 的归属未分离（外部实测证明两位与两个 `OPT_*` 寄存器双射，但未分离谁对应哪个引擎），因此成对清除；`--only` 只清其一时计划会额外警告。
- 边界：不证明 ECC（与这些位无关，无证据支持把两者混为一谈）；不放 AV1；不影响显存容量与 SM 数；`status_display(0x820c04)=0x1` / `status_disp_head(0x820c08)=0xf` 对应 chain1 bit 78..82，GA100 无显示输出，保持熔丝状态不清除。
- 切换 MIG 模式（`nvidia-smi -mig 1/-mig 0`）触发驱动内 FLR，把易失几何打回出厂 8192 MiB，必须重启由解锁程序恢复。
- 功能侧结果（8 路 MIG 并发、5 路 NVDEC 并发会话、`nvjpegDecode(HARDWARE)`、NvOF API 5.0、`NV_PTOP_DEVICE_INFO2` 槽位填充）出自外部实卡报告，本仓库未做功能侧验证；本仓库自行确认的是位段位置、FF 回放一致性与四对 `STATUS_OPT`/`OPT_*` 读数。

## A100 身份转换（`--a100`）

只需全部能力与 Gen4 时使用默认范围即可；`--a100` 不是解锁的一部分，是换身份。它在默认计划之外只追加身份本身：chain2 blk37（DEVIDA）`0x416A0942`、blk38（DEVIDB，VF id）`0x41EA0982`（熔丝编码 `device_id << 1`；真 A100 80GB PCIe 的两半是 `0x20B5` / `0x20F5`，本仓库卡出厂两半同为 `0x20C2`），以及 `MAGIC_BITS_D` 整字 `0x00200000`。清八个计算块速率档的两条记录（chain2 blk78 整字 + blk79 低字节，值按 die 算，见下条）与清掉该卡 chain1 `blk24..28` 里那些 fused RECONFIG 位的记录（值与条数按本卡读数算，见 `docs/BURNING.md` §14）不在其列——它们本就在默认范围里，换不换身份都要烧。外部报告只烧 DEVIDA 并把 DEVIDB 列为可选项（仅 vGPU 需要，且在刷完 vBIOS 之后），本仓库默认带上它以贴近真卡，`--skip pcie_devidb` 即回到报告的形态。

- **启动门槛比较熔丝 device id 与 VBIOS device id**，因此改完熔丝必须刷对应 A100 80GB PCIe vBIOS（ROM 不需修改）；熔丝未改而直刷 A100 ROM 会被拒。
- **计算块速率档：那两条记录在默认计划里，不属于身份改写。** 未烧的卡实测三块 die 的 `ss_ffma`/`ss_fmla16`/`ss_fmla32`/`ss_imla0..4` 读 `0x5`（1/32 档）、`ss_dp = 0x1`，而 `FEAT_READOUT_1 = 0`：那时跑满速靠的是驱动每次启动写入的易失覆盖 `feat_ovr_sm_spd_0(0x82381c)=0x88888888` / `feat_ovr_sm_spd_1(0x823820)=0x8`。那 8 个速率档在 FF 池里（chain2 `blk78` 整字 + `blk79` 低字节，2 行；定位过程与按卡记录见 [docs/BURNING.md](docs/BURNING.md) §8 末），**本卡已实烧并实测**：无覆盖冷启动八个 `ss_*` 全读 `0`，`FEAT_READOUT_1` 读 `0x00000040`，只剩 FP64 那一位（bit6）——`SS0`/`SS1` 不再需要覆盖就是满速档。得到的是"不再依赖那一步"，所以它与换不换身份无关；`--skip rate_select` 退出，计划会警告。FP64 那一档不在其中：它的 undo 位在 column fuse 上，FF 记录改不到，只能继续用 `SS1` 的 dp 位覆盖。
- **换身份会连带撤掉主机侧那套易失解锁，刷 vBIOS 不会把它换回来。** 解锁程序的 SEC2 postbl 路径按 PCI device id `0x20C2`/`0x2082` 命中才动手，下面这些都在那道门槛之后，熔成 `0x20B5` 之后全部不再施加（显存容量不在其内：两张卡实测 81920 MiB 正常）：
    - **计算块速率**：八个速率选择子（`ss_ffma`/`ss_fmla16`/`ss_fmla32`/`ss_imla0..4`）回到熔丝那一档，即 1/32。**FP64 不含在这八项之内**，它是独立的 `ss_dp`，本轮带的两条记录管不到它（undo 位在 column fuse），所以 FP64 仍需 `SS1` 的 dp 位覆盖。
    - **每 GPC 的 `SM_RECONFIG`**：判式是 `STATUS = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~RECONFIG_OVR)`，驱动那一步写 `0x820a40+gpc*4 = 0xff`，把最后一项整族抵消。2026-12-01 台架只读探针实测该步生效（八个 GPC 全 `0xff`），所以本仓库的卡从没在"没有 OVR"的状态下读过这一项。2026-12-03 那份外部读数把这一项的位置与内容都给了：`RECONFIG` 就是 chain1 `blk24..28` 里每 GPC 一字节，那块 die 的 `OVR` 读 0 而 `STATUS` 仍禁着两颗 TPC0，位段与判据见 `docs/BURNING.md` §14。于是默认计划按卡自己的读数派生清那些位的记录（那块 die 为 `0x00000681` + `0x00000701`，118 → 122 SM），`--skip tpc_reconfig` 退出；不带它们，任何没有那一步的启动都会扣掉四个 SM，而换身份把这件事定在了换身份后的第一次冷启动。本仓库那张 die 少的 8 颗（GPC0/2/6/7 各 bit0）不记在这一步头上，见 `docs/BURNING.md` §12。
    - **DRAM ECC**：`ECC_CTRL = 0x41` 由那一步写入，`OPT_ECC_EN` 出厂熔成 0 且该位在硬行里（FF 记录改不到），所以不跑解锁程序就没有 ECC。
  也就是说：八个速率选择子与 per-GPC RECONFIG 这两项已经由默认计划的记录落在 FF 里（`--skip rate_select` / `--skip tpc_reconfig` 把它们退回默认范围之外，那才归入身份改写的后果），所以刷完 A100 vBIOS 之后不跑解锁程序，拿到的是"FP64 仍限速、没有 ECC"的 A100，算力与 SM 数都不再依赖那一步——SM 那一项目前只有外部那块 die 的数字可引（四个，扣它的就是 chain1 `blk24..28` 里的 fused 位，默认计划按卡派生清它们的记录，见 `docs/BURNING.md` §14）；显存容量不受影响。要保住清单里其余几项，得把解锁程序的 devId 门槛放宽到 `0x20B5`：FP64 与 ECC 都没有 FF 入口，属于每次启动必须由主机侧做的一步。
- **DEVIDA 与 DEVIDB 同一轮烧完。** 打开一次烧写窗口的成本远高于多写一条记录，分两轮会把该成本付两次；只烧一半会让两份 id 停在不同世代，且门槛读哪一份无文档可依。`--skip` 其中一条会触发计划警告。
- `MAGIC_BITS_D(0x820520)=0x14680000`（CMP 出厂值）是 PCIe 能力宣告字，不代表实际速率，也不是启动门槛；清 bit25 即宣告 Gen4（默认计划已清，实测本仓库卡在整字未变时 Gen4 训练通过）。整字改写是本仓库的判断而非外部报告的步骤，`0x00200000` 无实测来源，故该计划会单独警告：不认可则 `--a100 --skip magic_d`，有真 A100 读数则 `--set magic_d=HEX`。
- 冷启动后芯片自认 `10de:20b5`，lspci、驱动、GSP/DevInit 一律按 A100 识别。平台必须能分配 128 GB 的 64-bit prefetchable BAR1（`Above 4G Decoding` 开、`CSM` 关、`Re-Size BAR` 开、`MMIO High Size ≥ 128G`）。平台支持 BAR1 协商时可下降到平台支持的最大值（BAR1 大小是一组离散档位，主机也支持协商时还可更小）。判据是 MMIO 窗口大小。
- 平台 POST 失败时带内无退路，只能 CH341A + SOP8 夹离线刷 SPI。
- 顺序：平台 BIOS 设置 → `nvflash --save` 备份本卡 CMP ROM → `ffscan.sh --a100` 出计划 → `verify` → 同一窗口内烧完 → 冷启动 → 刷 A100 vBIOS → 冷启动 → 重跑 `ffscan.sh` 确认 `[Fused device id]` 为 `0x20b5`。
- 状态：改熔丝 devid → 刷 A100 ROM → 识别为 A100 80GB PCIe 这条路线出自外部实测报告；本仓库验证的是 FF 编码与记录格式自洽（`gen --a100` 生成的正是那两条 id 记录，RECONFIG 那几条则是按每卡读数算出来的——外部那对 A100 的 `0x00000681` + `0x00000701` 与那块 8GB die 的单条 `0x00000681` 都由本仓库的计算复现，不是抄来的常量），未在自己的卡上走过该路线。平台侧结果一律按未验证对待。

## FF 行读取不可用时的处置

`ff_rows` 缺失或覆盖不全即视为未读，工具一律拒绝出计划。此时：

- 卡不空闲：`FFROWS=0 sudo bash scripts/ffscan.sh` 先只采 words，卡空闲后单跑 `python3 -m ffcalc.capture --read-ff-rows -o cards/<uuid>.json`；
- 外部读出 512 行后存为行文件（每行 `<行号> <值>`，十进制或 `0x`，行号可带前导零——直接抄快照的键即可，未烧行必须写 0，允许 `#` 注释与 dmesg 前缀），再 `python -m ffcalc mergeff cards/<uuid>.json ffrows.txt` 合并并重跑 `scan`（或 `gen --ffrows ffrows.txt`）。

`mergeff` 合并前校验快照已有每一行（行号 0–511、值为 32 位、同一行不得有两个值），任一不合格即 `FAIL:` 退出且不写入任何字节。保存为原子操作：同目录临时文件 → 回读校验 → 重命名。写回的 `ff_rows` 行号键统一补零为 3 位（`"000"`–`"511"`），落盘顺序即行号顺序；老快照的不补零键无需重采，下一次 `mergeff` 就地改写。外部行文件与快照同行不同值时以现场读取值为准并打印被覆盖的行。

## 退出码与消息

| 消息 / 命令 | rc | 含义与下一步 |
|---|---|---|
| `FAIL: <快照路径>: …` | 2 | 快照不可信（行号越界、值超 32 位、JSON 不完整、同行双值）。文件未被修改；修正后重跑或重新采集 |
| `REFUSED: ff_rows is empty / covers only …`（gen） | 2 | FF 快照不全，未写出计划；走「FF 行读取不可用时的处置」 |
| `REFUSED: … clears FBP … that fbp_defective marks dead …`（gen） | 2 | 目标值低于硬行天花板：硬行位 FF 记录够不到，影子寄存器会跟着目标变、显存不会在。确认要做该实验则 `--allow-hard-floor`；放行后的实测后果见 `docs/BURNING.md` §13 |
| `REFUSED: this burn leaves the four FB disable words marking different FBP sets …`（gen） | 2 | 该计划只动四个 FB word 中的一个：分区被点亮而它的 FB fabric 仍关着，是走不通的几何（`fbp_disable` 每 FBP 一位，另三个每 FBP 两位，同一个集合的两种写法）。消息直接给出四条 `--set`；快照本来就自相矛盾时只警告不拒绝，因为那不是本轮的错 |
| `FAIL: no snapshot in this run carries factory rows …`（defmap） | 2 | 传进来的快照只有 option words（`FFROWS=0` 的忙卡读数就是这种），没有出厂行就没有判别力；带行的快照或 `mergeff` 补行后重跑 |
| `FAIL: line N …`（rir） | 2 | RIR 读数解析不了（不是 8 行的行读数、一行两个值、行数超出）；槽位数是有分量的结论，宁可拒绝也不半读 |
| `SKIPPED (FF rows not read)`（scan 表格） | 1 | 同上，dump 已保存，补行后重跑 |
| `STILL partial: N of 266 FF rows unknown`（mergeff） | 1 | 行文件未列全（通常是未烧行未写 0） |
| verify `FAIL: …` | 1 | 换卡重采 / 排查 defective 是否被烧 / 先补 FF 行 |
| verify `OK: plan … belongs to card …` | 0 | 可烧 |
| burntool `REFUSED: …` | 1 | 计划、快照或窗口条件不满足，卡未被写入 |
| burntool `REFUSED: the plan's own analysis says it is incomplete (…)` | 1 | 计划出自一份没能问到某个字段族的快照（计划文件里的 `incomplete`，`docs/BURNING.md` §14）：`sim` 与 `verify` 只判断已经存在的记录，看不从没生成的行。重新采集快照再出计划；确认要按这份烧就用 `--allow-incomplete`，日志会写明这是按请求执行 |
| `WARN: INCOMPLETE: this plan carries no RECONFIG record …`（gen） | 0 | 计划文件本身完整，且写明缺哪一族；上一条 `REFUSED` 就是在这里落盘的标记上做的，见 `docs/BURNING.md` §5 |
| burntool `ABORT: …` | 3 | 控制器锁死 / 超时 / 未授权：停止一切 BAR0 读 → 整机断电 → 重新进窗口先 `CMD_SENSE`（`docs/BURNING.md` §7）。断点续烧安全 |
| burntool `plan warning:` / `NOTICE: … fused device id …` | 0 | 提示非错误：该计划改写熔丝 devid，后续欠一次 A100 vBIOS |
| `WARN: nvjpg_ofa_disable_bit146/bit371: OPT_*/STATUS_OPT_* not in this snapshot` | 0 | 快照缺该对字，本轮不出行；重新采集后 `gen`（媒体位本就在默认计划里） |
| `WARN: row cost of the media-engine bits on this card: N extra FF row(s)` | 0 | 该卡本轮的真实行代价；`--no-mig` 时不出现该警告 |
| `refusing to load the fuse probe` | 3 | 卡上有计算进程（`FFROWS=1` 时含解锁程序 keeper）；先停负载，`FORCE=1` 自行承担风险 |
| `insmod: … Resource temporarily unavailable` | — | 正常：探测模块打印完毕 `return -EAGAIN` 自卸载 |

## FF 记录格式

```
bits[4:0] = chain   bits[15:6] = 16-bit 块号   bits[31:16] = 块新值   (bit5 = 0 表示 FF)
```

例：`0x0fe805c1` = chain1 / block23 / data `0x0fe8`。链内后写覆盖先写，故新记录追加在最后一条已烧行之后。FF 池 222–487 共 266 行，上界由卡上报的 `IFF_RECORD(0x820050)=0x01fb01e8`（IFF 窗口 488–507）确定。

## 采集原理

目标内核拒绝 GPU BAR0 的 sysfs `resource0` mmap（BAR1/3 正常），故走 `samples/gen_probe_c.py` 从 `ffcalc/data/ga100-fuses.json` 生成的内核模块：`ioremap(bar0, PROBE_MAPLEN)` → `readl` 全表 → 可选 `CMD_READ` 读行 → `pr_info` → 自卸载。`PROBE_MAPLEN` 由表内最大偏移自动推导（当前 `0x9a5000`，覆盖到 `0x9a3c7c` 的 FB/HBM 侧寄存器），模块内对越界表项跳过读取——超出映射的 MMIO 读在带驱动的卡上是内核 OOPS。words 通道对设备零写入；`capture.py` 默认 `O_RDONLY` + `ACCESS_READ` 映射，只有 `CMD_READ` 与烧写路径请求可写映射。`ffscan.sh` 在检测到计算进程时拒绝 `insmod`。RIR 宏（行 0–7）不在读表里：切到该宏要写 `FUSEDEBUG` 的 bit1，words 通道就不再是零写入；本仓库不碰 RIR，该宏的读数一律作为外部数据输入（`rir` 命令）。原始日志格式：

```
FFPROBE <字段名> <寄存器物理地址> <32bit值>      # 熔丝行行名形如 ffrow.<行号>
```

`ffcalc/ingest.py` 按 BAR0 前缀分组、还原 option words、计算 fingerprint。

## 已确认事实

- 采集过的三张卡：两张 80 GiB 潜力（10 FBP，124 SM / 108 SM），一张 64 GiB 封顶（`defective 0x2d`）；defective 底线全部读到，option word 映射与研究数据一致。
- 硬行位置由本仓库自己的三张快照独立重算得到（`defmap`，非外部报告转抄）：`fbp_defective` = 行26 bit16..27 唯一解；`pes_defective` = 行34 bit20..行36 bit11 唯一解；`tpc_gpc2/4/5` 各一个偏移；`gpc`/`tpc_gpc7` 与 `fbpa`/`fbio`/`rop_l2` 互为别名。三块 die 的"两份不等值"行号完全相同（21 行：18、48–80 偶数、84、86、94），而 `CRC_STATUS` 仍是 `0x55`——"每个出厂行都有等值副本"在这 21 行上不成立。
- 清掉 defective FBP 的 disable 位实测：`STATUS_OPT_FBP` 跟随 `OPT_DISABLE`（读数与计划一致），但容量仍是硬天花板，且该卡 GSP-RM 停在 booter 取指（`PTOP_GFW_BOOT=0x1`、`gsp_riscv_status=0`）。所以"影子读数对上了"不是容量类计划的成功判据。
- 同一实验的完整往返（`GPU-b6b9f653…`，`docs/BURNING.md` §13）：影子宣告 10 分区、硅片 8 分区时，`CMD_SENSE` 重锁的整条 sense/latch 走不完——`EFP_STATUS` 0→1 而 `FUSECTRL` 停在 `0`（另一次 `0xBADF510E`），宏半完成，只能彻底断电；等待上限 2 s→20 s 无区别。根因是几何过宣告，vBIOS 档位只决定这一次能不能过：本卡恰好存在显存低一档的 vBIOS 且恰好那一档能通过，换上后同一条 SENSE 走完，随即烧 5 条回退记录（行 330–334）恢复出厂几何。没有可通过的档位时，该状态下没有带内退路。**核心与存储，不要开出厂标为坏的模块。**
- RIR：外部工具对本 bench 8 GB SKU 卡读出 rows 0–6 全 `0xffffffff`、row7 `0xffff0923`（16 槽耗尽，`0x0923` 为出厂 `row18:bit8` 强制 1 的记录，与该卡 row18/row19 仅差 bit8 相互印证）。本仓库不读也不写 RIR，只保留纯解码；槽位编号的低/高半字先后次序未定，故输出必附原始行字。
- RECONFIG 侧：外部那两份读数的记录值由本仓库从读数复现，不是抄来的常量（那对 A100 的两条 `0x00000681` + `0x00000701`，那块 8GB die 的单条 `0x00000681`）；GPC3/GPC4/GPC5/GPC7 的位置有读数支撑，GPC0/GPC1/GPC2/GPC6 是同一 stride 的外推，判式不闭合的位一律不出行。本台架三块卡的快照早于这一族进读表，`gen` 对它们报"未读"，SM 数的兑现本仓库从未测过（`docs/BURNING.md` §14）。
- 烧写闭环：一张卡 17 条记录（行 304–320），`CMD_PROGRAM=2` 确认（瞬时 `0xE00C0000`）、空白行读 0、CRC 自动重算（烧后仍 `0x55`）、冷启动 `BOOT0=0x170000a1`、潜力全部落地。细节与断言清单见 `docs/BURNING.md`。
- 两张已解锁的卡当前状态：512 行快照齐全、计划 0 记录、`IFF_RECORD=0x01fb01e8`、`CRC=0x55`、`EFP=1`、`DIS_PROGRAM=0`、`PRIV_MASK=PLM_FUSE_WDATA=0xffffffff`、`GFW_BOOT=0x3FF`。
- `DISABLE_GEN3_SPEED` 在 block39 的位归属（bit1 或 bit9）未定，默认两位全清；实测两位全清且 `MAGIC_BITS_D` 仅动 bit25 时 Gen4 训练通过。
- 10 GB SKU 每 FBP 折算容量按 4 GiB 估算。
- FF 行读出已内置：`ffprobe.ko` 默认执行 `CMD_READ` pass（协议与 ga100vfi 一致，Python 与 C 同源生成于 `ffcalc/ffmacro.py`），控制器忙则中止并保留已读行，工具按"读取不完整"拒绝出计划。

## 仓库结构

```
ffcalc/optionmap.py    option word ↔ FF chain/bit 映射、FF/IFF 行区间
ffcalc/ffrecord.py     FF 32-bit 记录编解码 + 链回放
ffcalc/ffrows.py       FF 行快照完整性判定 + 外部行文件解析/合并
ffcalc/hardrows.py     出厂硬行位段表 + 从快照穷举求解 + 按 FBP 的容量折算
ffcalc/reconfig.py     TPC 状态等式第四项（chain1 blk24..28）的读数归因、记录派生与复核
ffcalc/rir.py          RIR 记录编解码与槽位清点（纯计算，不碰卡）
ffcalc/ffmacro.py      融合宏协议（CMD_READ 读行、sense/arm/program_row、IFF 预演、写窗口判据；Python 与内核 C 同源）
ffcalc/burntool.py     断言式烧写 CLI（status / burn / swiff）
ffcalc/analyze.py      潜力分析与运行时状态
ffcalc/generate.py     计划生成（16-bit 块合并、行分配）
ffcalc/simulate.py     计划回放核对
ffcalc/ingest.py       探测日志 → UUID 化 dump + fingerprint
ffcalc/capture.py      sysfs BAR0 采集（内核允许映射的主机；--read-ff-rows 读行）
ffcalc/data/ga100-fuses.json   寄存器地址表
samples/gen_probe_c.py         从地址表生成 ffprobe.c
samples/build_sample.py        构造测试样本快照
scripts/ffscan.sh              一键采集与分析
docs/BURNING.md                烧写操作规程、寄存器实测值、运行时状态表
README_en.md / docs/BURNING_en.md  上述两份文档的英文版
tests/                         unittest，无外部依赖
```

## 测试环境

Debian 12，内核 6.18.x-trim，nvidia-open 610.x（含 cmpunlocker 的 p2p 与 rebar 修复补丁）。该内核对 NVIDIA BAR0 的 sysfs `resource0` mmap 返回 EINVAL，故默认走内核模块；其他内核可先用 `ffcalc/capture.py`。

## 数据来源与致谢

寄存器地址与 option word 位映射来自 [kate-land / ga100vfi](https://blog.kate.land/posts/using-voltage-glitching-to-unlock-the-a100/) 的社区研究，非 NVIDIA 官方文档；`CMD_READ` 读行流程（`FUSECTRL`/`FUSEADDR`/`FUSEDATA` 偏移、IDLE 判据、超时与地址恢复）照其 `gpu0-registers/gpu0-capture` 实现，见 `ffcalc/ffmacro.py`。媒体引擎与 MIG 一节另采信一份 CMP 170HX 的 floorsweep 报告（stock `nvidia-615srv-open` + `zagitta/gpu-unlock`，CC0），其中功能侧结论本仓库未复现，已在各处标注。硬行的存在、以及 `FUSEDEBUG` bit1 是 RIR 读多路器，出自 [ahnguyen17/ga100-fuse-re](https://github.com/ahnguyen17/ga100-fuse-re)；RIR 记录格式、`0x00950015` 这条已烧记录、"8 GB SKU 的 RIR 出厂已满 / 10 GB SKU 全空"出自 [lixiangwuxian/170hx-rir-tool](https://github.com/lixiangwuxian/170hx-rir-tool) 与 [cmp.wiki](https://cmp.wiki)（Unlocks、RIR fuse burn、Fuses and floorsweep maps 三页）。硬行的具体坐标不依赖这些来源：本仓库用 `defmap` 从自己的三张快照重算，一致与超出之处都写进「硬行与 RIR」一节；RIR 一侧本仓库没写过任何东西，也没读过那个宏。

## License

MIT（见 LICENSE）。
