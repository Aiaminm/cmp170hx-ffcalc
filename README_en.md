# ffcalc — GA100 CMP 170HX fuse unlock pre-calculator

> English version of [README.md](README.md). Content and section numbering match; every `§` below refers to [docs/BURNING_en.md](docs/BURNING_en.md), the English version of [docs/BURNING.md](docs/BURNING.md).

Offline companion to the [kate-land GA100 VFI study](https://blog.kate.land/posts/using-voltage-glitching-to-unlock-the-a100/): read-only capture, potential analysis, plan generation, replay verification, optional assertion-driven burn execution. Python standard library only, plus one self-unloading kernel probe module on the capture side. No code dependency on cmpunlocker.

> **Fuse burning is physically irreversible; a wrong target can destroy the card.** Every assertion in planning, verification and burning must actually hold, and data must be cross-checked (`verify` / `sim` / an external row reader / another known-good card). Any mismatch stops the run. The operator carries the risk.

> **Core and memory stacks obey the factory mask strictly**: `*_disable` may only add to `*_defective`, never clear below it. Enabling a module the factory marked bad gains no compute and no memory; measured instead were GSP failing to boot and the fuse macro left half-complete (`docs/BURNING_en.md` §13).

## Dependencies

- Python ≥ 3.6 (analysis runs fully offline)
- Capture side (Linux): `gcc`, `make`, `linux-headers` matching the running kernel, `sudo`, a machine with the nvidia driver loaded (`nvidia-smi` correlates UUIDs; without it, cards are identified by fingerprint)

## Subcommands

| Command | Purpose |
|---|---|
| `scan --dir collected [--outdir cards --plans plans] [--no-mig] [--a100]` | full-table potential analysis; saves dump and plan per UUID; no plan when FF rows are unknown (rc=1) |
| `report dump.json` | single-card analysis: hard-row ceiling, potential, media engines/MIG, runtime state, fused identity |
| `gen dump.json -o plan.json [--ffrows ffrows.txt] [--no-mig] [--a100] [--only …] [--skip …] [--set k=v]` | generates FF burn records (16-bit blocks merged automatically); refuses when FF records were not read (rc=2, no file) |
| `sim dump.json plan.json [--ffrows ffrows.txt]` | field-by-field replay check |
| `verify <plan> --dir collected [--ffrows ffrows.txt] \| --dump dump.json` | UUID / fingerprint / replay verification |
| `mergeff dump.json ffrows.txt` | merges externally read FF rows; reports coverage completeness |
| `defmap dump.json... [--pin [card:]field=HEX] [--keys field]` | re-derives from snapshots where `*_DEFECTIVE` sits in the factory hard rows (0–221) and proves `*_disable` is not there (pure computation; needs snapshots containing factory rows) |
| `rir 0x… ×8 \| --file file` | decodes externally read RIR macro rows and counts free slots (pure computation: RIR is neither read nor burnt here) |
| `burntool status --bdf …` | write-window predicate (read-only) |
| `burntool burn plan.json --dump dump.json --bdf … [--rows 315] [--force] [--yes] [--allow-incomplete]` | assertion-driven burning (`docs/BURNING_en.md` §5) |
| `burntool swiff plan.json [--dump …] [--rows …]` | applies plan records as volatile IFF fuses for this boot, undone by cold boot (`docs/BURNING_en.md` §6; measured ineffective on this bench's cards) |

Common flags: `--set fbp_disable=0x840` sets a target explicitly (value grammar as in snapshots: `0x` is hexadecimal, a bare number is decimal, a bad value is `FAIL`, not a traceback). `--only` / `--skip` filter fields; the four FB fields are four spellings of one decision and must move together (`--only fbp_disable,fbpa_disable,fbio_disable,rop_l2_disable`); a plan given only `fbp_disable` is refused. All three flags also accept family names: `tpc_reconfig` is the eight per-GPC RECONFIG fields (`docs/BURNING_en.md` §14). `--no-mig` restores the three media-engine fields to factory state. `--allow-hard-floor` permits a target below the factory defect floor (refused by default; see "Hard rows and RIR").

## Plan scope

The default scope (no flags) releases all compute on the card, gets Gen4, unlocks the media engines, clears the eight compute-block rate selects, and clears the fused per-GPC RECONFIG bits in this card's chain1 `blk24..28`:

| Scope | Fields | Result | Cost |
|---|---|---|---|
| default | `fbp/fbio/fbpa/gpc/tpc/pes/rop_l2/nvlink/sys_pipe` + PCIe Gen3/4 + the three media-engine floorsweep fields + `rate_select` + `tpc_reconfig` | 80 GiB + all SMs + NVLink + Gen4 + 5 × NVDEC / NVJPG0 / OFA0 + MIG `8g/4g/2g/1g`, with the compute rate and the RECONFIG cancellation no longer depending on that host-side volatile write; card stays `CMP 170HX` (for the meaning of "all SMs" and the measured margin on the three dies, see "Hard rows and RIR") | media engines, both rate records and the RECONFIG records are irreversible; vBIOS untouched |
| `--no-mig` | removes those three fields | media engines stay factory-off, MIG stays a single `1g`; everything else unchanged | — |
| `--mig` | identical to the default (spells the three fields out) | as default | accepted for old scripts and manual command lines |
| `--skip rate_select` / `--skip tpc_reconfig` | removes the two rate records / the RECONFIG family | today's speed and today's SM count are unchanged, because the host still writes both overrides every boot; what continues is the dependence — a boot with no unlocker, or a devId its gate does not match, is back to 1/32 compute and a few SMs short (`docs/BURNING_en.md` §8, §14) | — |
| `--a100` | the default scope + both halves of the fused device id + the whole `MAGIC_BITS_D` word, nothing else | card reports as A100; the identity adds nothing beyond itself, since both families above are already in the default scope | one invasive vBIOS flash; platform needs a 128 GB MMIO window; POST failure leaves only offline SPI flashing; after the identity change the host-side volatile unlocks (FP64 beyond the eight rate selectors, ECC, and the CFG1/LMR step) need their devId threshold widened — the rate and RECONFIG items are already fused by the default plan, so withdrawing that step no longer touches them; memory capacity unaffected (81920 MiB measured) |

The three media-engine fields are now default (`--mig` spells them out, `--no-mig` removes them). Both reasons for that change were measured locally: the benefit is verified (5-way NVDEC decode, NVJPG0, OFA0, MIG multi-instance), and the cost is lower inside the same round — riding along with the capability records, these bits travel in blocks that are rewritten anyway, typically 1 extra row, whereas back-filling costs 3 rows (measured on both unlocked cards). One fewer round is also one fewer trip into the write window.

The eight compute rate selects and the per-GPC RECONFIG bits are in the default scope for a different reason than the media engines: they add no capability, they are the other half of one state. The host-side unlocker writes `feat_ovr_sm_spd_0/1` and `SM_RECONFIG_OVR` every boot to hold off both fused states, and those writes happen only while the PCI device id reads `0x20C2`/`0x2082`. That is to say this card runs at full rate and full SM count today because the host-side unlocker overwrites those fuse states every boot, and what these records establish is the state of no longer depending on that step — which is a property of the card, not of any identity change (`docs/BURNING_en.md` §8, §14).

`--no-mig` and `--a100` are independent, in either order: engine bits are in chain1, while the identity word and the capability word of `--a100` are in chain2, so merging them into one plan cannot cause overwrite. The default RECONFIG records are in chain1 too, but in `blk24..28`, which does not overlap the media-engine blocks. The plan is sorted by chain, then block, so RECONFIG rows precede chain2 identity rows; that ordering is load-bearing, see `docs/BURNING_en.md` §14.

## Workflow

### 1. Capture and analysis

```sh
git clone <repo> && cd ffcalc
sudo bash scripts/ffscan.sh              # default scope (media-engine unlock included)
sudo bash scripts/ffscan.sh --no-mig     # media engines stay factory-off
sudo bash scripts/ffscan.sh --a100       # adds the identity rewrite (--no-magic-d changes devid only)
```

The script builds `ffprobe.ko`, reads 130 registers on every CMP 170HX (device `0x20c2`; identity-already-rewritten cards read `0x20b5`, both are recognised), reads all 512 physical fuse rows via `CMD_READ` (writing only `FUSEADDR`/`FUSECTRL`; aborts if the controller is not IDLE and reports the partial read), then correlates UUIDs and prints the table. Since 2026-12-03 the readout table includes the per-GPC `RECONFIG(0x820788+gpc*4)`, `RECONFIG_OVR(0x820a40+gpc*4)` and `0x820838+gpc*4` families (`docs/BURNING_en.md` §14). Older snapshots have no readings for them, and the tool reports "not read" rather than 0; RECONFIG verdicts and records appear only after a re-capture:

```
card UUID                                BDF           FB now->max    SM  FP         plan
GPU-38bbb4b3-…-0cce33417b95              0000:05:00.0  80->80 GiB    124 fc497d01…  plans/38bbb4b3-….burn.json (0 records)
```

| Column | Meaning |
|---|---|
| `FB now->max` | current memory → hardware potential. Equal values equal to the factory number mean the card is capped by physical defects: burning gains nothing |
| `SM` | SMs releasable within the defective floor |
| `FP` | first 16 hex digits of sha256 over all `*_DEFECTIVE` words and the SBFE bits. Physical defects do not change with burning or reboots. A same-batch card's pre-burn fingerprint may equal another card's post-burn fingerprint, so card and plan matching uses the UUID |
| `plan` | this card's plan; `SKIPPED (FF rows not read)` means the FF rows were incomplete and no plan was emitted (see "When FF row reading is unavailable") |

### 2. The plan file

`plans/<uuid>.burn.json` is the only file a burner reads. Each record corresponds to one physical fuse row:

```json
"burn": [ { "row": 297, "record": "0x80070141", "chain": 1, "block": 5,
            "old": "0x9867", "new": "0x8007", "fields": ["fbio_disable"] } ]
```

| Field | Meaning |
|---|---|
| `row` | target row, always inside the FF pool 222–487; placed automatically after this card's last burnt row |
| `record` | 32-bit value to burn; encoding in "FF record format" |
| `chain` / `block` | readable decomposition of the record |
| `old` → `new` | current block value as replayed from the FF snapshot → effective value after burning; adjacent fields merge into one record per block |
| `fields` | which option words' bits the record actually changes in that block, i.e. the reason for burning it |

Top level also holds `uuid` / `fingerprint` (plan identity), `targets` (target value per option word), `analysis` (FB/SM potential; `analysis.media` for media engines and MIG, present in the default plan with `planned` false under `--no-mig`; `analysis.hard` for the hard-row ceiling; `analysis.reconfig` for the four terms of the TPC equation and the derived records — narrowed to the records the plan actually carries, so record values agree with `burn`, and showing this card's full accountable readout when the plan carries none of them, §14), and `warnings`.

`cards/<uuid>.json` is the full snapshot, and plans derive from it:

| Field | Meaning |
|---|---|
| `uuid` / `fingerprint` / `bdf` | card identity (slot changes, UUID does not) |
| `sku` | `8gb` / `10gb`; selects the per-FBP capacity folding |
| `ff_rows` | full 512-row snapshot (0–221 factory OTP, 222–487 FF, 488–507 IFF); unburnt rows are 0. A plan's existence and correctness depend entirely on this field's completeness. Row keys are stored as 3-digit zero-padded decimal `"000"`–`"511"`: on-disk JSON sorts string keys lexicographically, so padding makes lexicographic order equal row order and row-by-row review is not misled. Unpadded and `0x` keys remain readable; the same row spelled both ways with different values is refused, and the next `mergeff` pads in place. Values accept `"0x0fe805c1"` and `267006913` (bare numbers, leading zeros included, are decimal). Reading is normalised in `ffcalc/dump.py`; new values are written as `0x%08x` |
| `option_words` | current effective values (`status` over `fused`, including the `*_defective` floor); `xxx__fused` marks the two disagreeing |
| `info` | read-only status words: fuse macro (`crc_status`, `efp_status`, `dis_program`, `dsov_status`, `fuse_debugctrl`, `fuse_debugctrl_plm`, `priv_mask`, `plm_fuse_wdata`, `wdata_wr_secure`, `iff_record`, `en_sw_override`), feature-override island (`feat_ovr_*`, `feat_readout_1`), fused rate selectors (`ss_*`), ECC (`opt_ecc_en`, `ecc_ctrl`), memory geometry (`fbpa_cfg1`, `mmu_lmr`, `cstatus_ramamount`), board level (`gfw_boot`, `opt_pcie_lane_*`, `hbm_pll_*`), media-engine `OPT_*`/`STATUS_OPT_*` pairs, and per GPC the four TPC words (`tpc_reconfig_gpcN` = `0x820788+gpc*4`, `tpc_reconfig_ovr_gpcN` = `0x820a40+gpc*4`, `tpc_latch_gpcN` = `0x820838+gpc*4`, §14). The address table also lists addresses never read here (that family's fields come from external readings): unimplemented BAR0 reads return `0xBADFxxxx`, stored verbatim, and consumers treat it as "not read", never as a value |
| `read_only` | whether the capture performed zero writes (false once `CMD_READ` ran) |

`collected/` is the raw archive: `bar0map.tsv` (BDF, BAR0 physical base, UUID), `probe_<bdf>.txt` (dmesg excerpt, `FFPROBE <name> <address> <value>`; `ffrow.<n>` is row n, `ffrow_error` means row reading aborted), `kprobe/` (module source and build output). These, like `cards/` and `plans/`, are artifacts and are not committed.

### 3. Pre-burn verification

```sh
python -m ffcalc verify plans/<uuid>.burn.json --dir collected
```

Re-captures on the spot and refuses four cases: no card with this UUID; UUID matches, fingerprint does not; FF rows incomplete; replay fails (target row occupied, `old` mismatch, target not reached). Only `OK` with rc=0 permits burning.

### 4. Burning

```sh
python3 -m ffcalc.burntool status --bdf 0000:05:00.0
python3 -m ffcalc.burntool burn   plans/<uuid>.burn.json --dump cards/<uuid>.json \
    --bdf 0000:05:00.0 --rows 315      # single row first
python3 -m ffcalc.burntool burn   plans/<uuid>.burn.json --dump cards/<uuid>.json \
    --bdf 0000:05:00.0                  # then the full plan
```

The card must be inside the burn window (`docs/BURNING_en.md` §4); execution order and assertions in §5; controller lock-up handling in §7. `burntool swiff` rehearses the same plan in the IFF window first, undone by cold boot at no fuse cost (§6).

### 5. Cold-boot loop

Power-cycle (FF is re-parsed only at the boot edge), then re-run `sudo bash scripts/ffscan.sh`: the defective fingerprint must be unchanged (SBFE bits flipping to 1 is expected), `FB now->max` and the plan reflect post-burn state, burnt fields disappear and remaining records move to later rows. After every round the old plan is void.

## Fuses and runtime state

FF records define the resource set (usable FBP/GPC/TPC/PES/ROP-L2, NVLink, SYS_PIPE, media engines, PCIe generation, fused device id). Rate selectors, the ECC switch and memory geometry mapping are not carried by the FF pool: they are volatile registers written every boot by the host-side unlocker, and revert to factory values after power loss or an in-driver FLR. Neither layer implies the other: this repository's cards have `OPT_ECC_EN` fused to 0 while `ECC_CTRL` reports enabled for this boot, and the rate select words are still factory values while the compute blocks do not throttle.

The `[Runtime state (BAR0, this boot)]` section of `report` prints the latter; measured values and per-item explanation in `docs/BURNING_en.md` §8. Missing words show `not read`, never 0. A third layer belongs to neither: the `STATUS = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~OVR)` equation. `report` prints its four terms and the derived records in a separate `[RECONFIG]` section, see `docs/BURNING_en.md` §14.

## Hard rows and RIR (the other half of the capacity ceiling)

`*_DISABLE` is in the FF pool and burnable; `*_DEFECTIVE` is in the factory hard rows (0–221), out of reach for FF records — a record encodes `(chain, block)`, and no `(chain, block)` lands on a hard row. Memory potential therefore has two numbers: what the silicon allows (set by `fbp_defective`, not changeable by burning) and what FF records can still release (the difference between current `fbp_disable` and `fbp_defective`). `[Hard rows]` in `report` prints both separately; `analysis.hard` carries the same data.

- **Positions are recomputed from snapshots by `defmap`, not copied**: rows 0–221 are taken as redundant pairs, even rows are concatenated into a fixed-width string of 111 words / 3552 bits, every offset is enumerated, and each card's shadow reading must equal its option word. Three cards (`fbp_defective` `0x840`/`0x840`/`0x2d`, other defective fields also differing) solve `fbp_defective` uniquely at `row26 bit16..27` and `pes_defective` uniquely at `row34 bit20..row36 bit11` (crossing words, solvable only in the flattened string), with one offset each for `tpc_gpc2/4/5`; `gpc`/`tpc_gpc7` and `fbpa`/`fbio`/`rop_l2` are mutual aliases (current samples cannot separate them, and `defmap` reports alias rather than forcing a choice). With one card it reports "not discriminated" instead of the table's answer: a non-repeating pattern on one die is a property of that die, not evidence.
- **Negative evidence matters equally**: `--pin 38bbb:fbp_disable=0x852` asserts "this die read the field as 0x852 at some point" (the pre-burn value). Hard rows are static, so one die cannot read two values at one offset ⇒ candidates go to zero, i.e. the field is not in a hard row. All three cards' `*_disable` give this result, which is why burning `fbp_disable` never changed a defective mask. `--keys fbp_disable,pes_disable` prints such fields without `--pin`, but the reading must be understood: in factory state `disable == defective`, and both burnt cards have landed on the defective set, so without a pin the only candidate for `fbp_disable` is the `fbp_defective` window. `defmap` states that explicitly ("not a hard-row field; the two words merely read alike in this sample batch") rather than treating it as a contradiction.
- **Row 26 is a self-consistency check**: in all three dies, every set bit of row 26 is explained by a field already located or already listed as an alias — bits 0..7 are one alias of `gpc_defective` (the card with GPC5 defective reads `0x20` there), bits 16..27 are `fbp_defective`, bits 28..31 are the low 4 bits of the 24-bit paired mask. This is the origin of row26 bit28/29, listed as "meaning unproven" in the source document: an 8-partition card has FBP0 defective ⇒ the paired bits are `11`; a 10-partition card has FBP0/1 good ⇒ the high half word is 0. Where an alias candidate window shares bits with a uniquely located field, `defmap` flags it separately (two option words do not read one fuse bit, so that candidate is least likely) instead of listing it as an equal candidate.
- **Option-word-only snapshots cannot discriminate**: `ffscan.sh FFROWS=0` (busy card) writes snapshots without factory rows. Such a snapshot is not treated as an all-zero array — that would report "not read" as "not in a hard row" — but excluded and named in the header. If no snapshot in the batch has factory rows, `defmap` fails with `FAIL`.
- **Four registers, one decision**: `fbp_defective` is a 12-bit mask; `fbpa`/`fbio`/`rop_l2_defective` are 24-bit with two bits per FBP (FBP i = bits 2i, 2i+1). On all three cards the three fold to the same FBP set, so `report` uses that as a snapshot self-check needing no extra data, and prints `CROSS-CHECK FAILS` otherwise (`samples/blog_card_example.json` has fbio/rop_l2 not paired at all, so its capacity may only be read from `fbp_defective`). The four `*_disable` words are the writable side of the same decision (identical on all three dies, before and after burning) and are self-checked the same way: equal prints one line, unequal prints `CROSS-CHECK FAILS`, and words that were not read are named with "not self-checked" stated (not self-checked is not passed). `gen` refuses inconsistency caused by **this round only** — changing one word while three stay is lighting a partition whose FB fabric is off. Pre-existing inconsistency only warns, since no FF record can undo a word left by someone else.
- **Memory stacks obey the mask strictly**: `*_disable` may only be a superset of `*_defective`. FF records can add disable to a live partition, not read a `*_defective` partition as alive. Clearing those partitions' disable bits gains no memory and, measured, drags the fuse macro into a half-complete state — every power-up stops at `CMD_SENSE`, the window is voided, and there is no reliable in-band recovery (this card happens to own a lower-step vBIOS that passes that step, which is specific to this card and not reproducible; `docs/BURNING_en.md` §13). Same on the core side: defective bits in `gpc`/`tpc`/`pes` are not a quota.
- **SM side, measured on three dies**: FF records affect only `DISABLE & ~DEFECTIVE`, and on all three dies that set is 0: the fuse-allowed SM ceiling is already fully released (`GPU-38bbb4b3…` 124, `GPU-85b20be7…` 108; what `gpc_defective`/`tpc_gpcN_defective` blocks cannot change). `GPU-b6b9f653…` is allowed 124 but runs 116: the missing 8 are disable added by runtime registers (the `0x820838+gpc*4` family), unrelated to fuses and unchanged by burning (`docs/BURNING_en.md` §12). All of this holds while the card remains a CMP 170HX and the unlocker runs. The equation's fourth term `RECONFIG` lives in chain1 `blk24..28`; on all three bench dies several of those bytes are fused to 1 from the factory and are cancelled every boot only by the host's `OVR=0xff`. Any boot without that write — no unlocker running, or a device id its gate does not match — moves those bits from cancelled to effective, so the default plan already derives records that clear them from the card's own readings; taking an A100 id only puts a date on the matter (`docs/BURNING_en.md` §14).
- **A target that clears disable bits in defective blocks prints `REFUSED` (rc=2)**; `--allow-hard-floor` permits it explicitly. Measured consequences when permitted: `STATUS_OPT_FBP` follows `OPT_DISABLE` (a shadow register is not the silicon), capacity stays at the hard ceiling, and GSP-RM fails to boot (`PTOP_GFW_BOOT=0x1`, `gsp_riscv_status=0`). The full round trip (macro half-complete, `CMD_SENSE` stopping every time, window recovered only by a coincidentally usable lower-step vBIOS, 5 revert records) is in `docs/BURNING_en.md` §13. Potential always folds from `target | defective`, on both the FB and the SM side, so `--set fbp_disable=0x0` on a card with 10 usable and 2 defective reports 80 GiB, not 96 GiB.
- **RIR is the only mechanism that can override hard rows**: 8 rows × 2 16-bit records = 16 slots, `rec = (abs_bit << 2) | (value << 1) | 1`, `abs_bit = row*32 + bit`; a record replaces that bit's **reading** in the main array, in either direction (a burnt 1 can be read as 0). The `rir` command only decodes. This bench's 8 GB SKU card was read externally as rows 0–6 all `0xffffffff` and row7 `0xffff0923`: all 16 slots exhausted (`0x0923` is the factory record forcing 1 at `row18:bit8`, corroborated by that card's row18/row19 differing only in bit8). One hard-row bit costs one record, so this card's 64 GiB ceiling has no writable entry point — a reason independent of "we do not intend to touch RIR". The 10 GB SKU's slots are reported externally as all empty; never read on this bench, so recorded as possible but unproven.

## Media engines and MIG (unlocked by default, skipped with `--no-mig`)

Media engines and MIG slicing are controlled by chain1 (`TOP_FS`) floorsweep fields, not by a driver decision keyed on `10de:20c2` and not by a VBIOS lock. The default plan clears three of them (`sys_pipe_disable` is in the default plan too):

| Field | Location | Factory value | After clearing |
|---|---|---|---|
| `nvdec_disable` | chain1 `blk8[15:11]` (bit 139..143) | `0x1f` | 5 hardware video decoders (H264/HEVC/VP9/MPEG2/JPEG). Not AV1: GA100 NVDEC has no AV1 block |
| `nvjpg_ofa_disable_bit146` | chain1 `blk9[2]` | `1` | one of NVJPG0 and OFA0 (see below) |
| `nvjpg_ofa_disable_bit371` | chain1 `blk23[3]` | `1` | as above; the bit sits between `nvlink_disable[2:0]` and `sys_pipe_disable[11:4]`, so the three fields merge into record `0x000005c1` |
| `sys_pipe_disable` (already default) | chain1 `blk23[11:4]` | `0xfe` | 8 SYS_PIPEs, i.e. the full `8g/4g/2g/1g(+me)` MIG profile set |

- **Fuses only**: with `FUSE_EN_SW_OVERRIDE(0x820040)=0`, volatile writes to `CTRL_OPT_*` (`0x82080c` NVJPG / `0x820824` NVDEC / `0x820a30` SYS_PIPE) cannot move `STATUS_OPT_*`, and writing `0x820378`, `0x8203a4`, `0x820824`, `0x82080c` directly inside the write window is equally ineffective. This override path is dead for floorsweep bits only; the feature-override island (`0x8238xx`, rate/ECC/geometry) is a different mechanism, written every boot by the host.
- **Zero-defect proof**: these engines have no `*_DEFECTIVE` register; hardware computes `STATUS_OPT_* = OPT_DISABLE | OPT_DEFECTIVE`, so `STATUS_OPT == OPT_DISABLE` is proof of no defect. Measured on two cards: `nvdec/status_nvdec = 0x1f/0x1f`, `nvjpg = 0x1/0x1`, `ofa = 0x1/0x1`, SYS_PIPE `0x8203a4/0x820e30 = 0` and `sys_pipe_defective = 0`. Records are emitted only when the snapshot read the matching `OPT`+`STATUS` pair; missing words are skipped with a warning and `--set` cannot bypass that.
- **Row cost**: records write whole blocks, so the cost depends on whether the block is rewritten this round anyway. The default plan is that round and measured 1 row (only `blk9` added); a card with capability records already burnt and media bits not needs 3 rows (one each for `blk8`/`blk9`/`blk23`). `gen` prints this card's actual number for this round; under `--no-mig` those rows do not exist and unlocking later pays the 3-row tier. Defaulting to burning them takes exactly that difference: the same bits cost two fewer rows in the same round, plus one fewer trip into the write window.
- The mapping of `bit146` and `bit371` to NVJPG/OFA is not separated: external measurement proves both bits are in bijection with the two `OPT_*` registers, but not which bit is which engine. They are therefore cleared as a pair, and `--only` clearing one adds a warning.
- Boundaries: no claim about ECC (unrelated to these bits; no evidence supports conflating them); no AV1 promise; no effect on memory capacity or SM count. `status_display(0x820c04)=0x1` / `status_disp_head(0x820c08)=0xf` map to chain1 bits 78..82; GA100 has no display output, so they keep their fused state.
- Switching MIG mode (`nvidia-smi -mig 1/-mig 0`) triggers an in-driver FLR that reverts the volatile geometry to the factory 8192 MiB; a reboot is required for the unlocker to restore it.
- Functional results (8-way MIG concurrency, 5 concurrent NVDEC sessions, `nvjpegDecode(HARDWARE)`, NvOF API 5.0, `NV_PTOP_DEVICE_INFO2` slots filled) come from an external real-card report; no functional verification was done here. What was confirmed here is the field positions, FF replay consistency, and the four `STATUS_OPT`/`OPT_*` pairs.

## A100 identity conversion (`--a100`)

The default scope suffices for full capability plus Gen4; `--a100` is not unlocking, it is an identity change. Beyond the default plan it adds the identity itself: chain2 blk37 (DEVIDA) `0x416A0942` and blk38 (DEVIDB, VF id) `0x41EA0982` (fuse encoding `device_id << 1`; a real A100 80GB PCIe has `0x20B5` / `0x20F5`, this repository's cards have `0x20C2` in both halves), and `MAGIC_BITS_D` as the whole word `0x00200000`. The two records clearing the eight compute rate selectors (chain2 blk78 whole word + blk79 low byte, values computed per die, next bullet) and the records clearing the fused RECONFIG bits in this card's chain1 `blk24..28` (values and count computed from this card's readings, `docs/BURNING_en.md` §14) are not part of it: they are already in the default scope, burnt whether or not the id moves. The external report burns DEVIDA only and lists DEVIDB as optional (vGPU only, after the vBIOS flash); this repository includes it by default to match a real card, and `--skip pcie_devidb` restores the report's shape.

- **The boot threshold compares the fused device id with the VBIOS device id**, so after the fuse change the matching A100 80GB PCIe vBIOS must be flashed (the ROM needs no modification). Flashing an A100 ROM before the fuse change is rejected.
- **Rate selectors: the two records are in the default plan, not part of the identity change.** On unburnt cards all three dies read `0x5` (1/32 step) for `ss_ffma`/`ss_fmla16`/`ss_fmla32`/`ss_imla0..4` and `ss_dp = 0x1`, with `FEAT_READOUT_1 = 0`: full speed then comes from the volatile override written every boot, `feat_ovr_sm_spd_0(0x82381c)=0x88888888` / `feat_ovr_sm_spd_1(0x823820)=0x8`. Those 8 selectors are in the FF pool (chain2 `blk78` whole word + `blk79` low byte, 2 rows; derivation and per-card records in [docs/BURNING_en.md](docs/BURNING_en.md) §8, end of section), **and this card has them burnt and measured**: with no override after a cold boot, all eight `ss_*` read `0` and `FEAT_READOUT_1` reads `0x00000040`, leaving only the FP64 bit (bit6) — `SS0`/`SS1` are the full-speed step without an override. What they establish is no longer depending on that step, which is independent of any identity change; `--skip rate_select` opts out and the plan warns. FP64 is not among them — its undo bit is on a column fuse, out of reach for FF records, so it still needs the `SS1` dp-bit override.
- **The identity change also withdraws the host-side volatile unlocks, and flashing the vBIOS does not restore them.** The unlocker's SEC2 postbl path acts only on PCI device id `0x20C2`/`0x2082`, so everything below stops once the fuse reads `0x20B5` (memory capacity is not among them: both cards measured 81920 MiB):
    - **Compute rates**: the eight selectors (`ss_ffma`/`ss_fmla16`/`ss_fmla32`/`ss_imla0..4`) return to the fused step, 1/32 — unless the two records are already burnt, which the default scope does (§8, end); then the fuse says full speed and the withdrawn write changes nothing. **FP64 is not one of them**: it is its own `ss_dp`, out of reach for the two records in the default plan (undo bit on a column fuse), so FP64 still needs the `SS1` dp-bit override.
    - **Per-GPC `SM_RECONFIG`**: the predicate is `STATUS = DISABLE | DEFECTIVE | CTRL_OPT | (RECONFIG & ~RECONFIG_OVR)`, and the driver writes `0x820a40+gpc*4 = 0xff`, cancelling the whole last term. A read-only bench probe on 2026-12-01 measured that step as active (all eight GPCs `0xff`), so this repository's cards never read the term without OVR. The 2026-12-03 external reading supplied location and content: `RECONFIG` is one byte per GPC in chain1 `blk24..28`; that die read `OVR` as 0 while `STATUS` still disabled two TPC0s. Fields and criteria in `docs/BURNING_en.md` §14. The default plan therefore derives records clearing those bits from the card's own readings (for that die `0x00000681` + `0x00000701`, 118 → 122 SMs) — no `--a100` needed to ask for them. Without them, any boot lacking that write is four SMs short of its own ceiling, and an identity change defers that consequence to the first cold boot. The 8 SMs this repository's die was missing (GPC0/2/6/7, bit0 each) are not attributed to this step, see `docs/BURNING_en.md` §12.
    - **DRAM ECC**: `ECC_CTRL = 0x41` is written by that step; `OPT_ECC_EN` is fused to 0 and that bit is in a hard row, out of reach for FF records, so without the unlocker there is no ECC.
  Consequence: the eight rate selectors and per-GPC RECONFIG are already fused by the records of the default scope (`--skip rate_select` / `--skip tpc_reconfig` are what restores that dependence), so flashing an A100 vBIOS and not running the unlocker leaves an A100 with FP64 still limited and no ECC — compute rate and SM count no longer depend on that step. On SMs the only citable number is that external die's (four, deducted by the fused bits in chain1 `blk24..28`; the default plan derives per-card records clearing them, `docs/BURNING_en.md` §14). Memory capacity is unaffected. Keeping the remaining items requires widening the unlocker's devId threshold to `0x20B5`: FP64 and ECC have no FF entry point, so they are a per-boot host-side step.
- **DEVIDA and DEVIDB burn in one round.** Opening a burn window costs far more than one extra record, and two rounds pay it twice; one half alone leaves the two ids in different generations, with no documentation on which one the threshold reads. `--skip` on either triggers a plan warning.
- `MAGIC_BITS_D(0x820520)=0x14680000` (CMP factory value) is a PCIe **capability advertisement**: not the actual rate, not a boot threshold. Clearing bit25 advertises Gen4 (already cleared by default; this repository's card trained Gen4 with the whole word unchanged). Rewriting the whole word is this repository's judgement, not a step from the external report, and `0x00200000` has no measured provenance, so the plan warns about it separately: reject it with `--a100 --skip magic_d`, or write a real A100 reading with `--set magic_d=HEX`.
- After cold boot the chip reports `10de:20b5`; lspci, driver and GSP/DevInit all identify an A100. The platform must allocate a 128 GB 64-bit prefetchable BAR1 (`Above 4G Decoding` on, `CSM` off, `Re-Size BAR` on, `MMIO High Size ≥ 128G`). Where the platform supports BAR1 sizing it may come down to the largest size the platform offers (BAR1 sizes are discrete steps, smaller still when host-side sizing is also supported). The criterion is MMIO window size.
- If the platform fails POST there is no in-band recovery: offline SPI flashing with CH341A + SOP8 clip.
- Order: platform BIOS settings → `nvflash --save` this card's CMP ROM → `ffscan.sh --a100` for the plan → `verify` → burn everything in one window → cold boot → flash A100 vBIOS → cold boot → re-run `ffscan.sh` and confirm `[Fused device id]` is `0x20b5`.
- Status: the route "change the fused devid → flash an A100 ROM → identified as A100 80GB PCIe" is from an external measured report. What was verified here is FF encoding and record-format self-consistency: `gen --a100` produces exactly those two id records, and the RECONFIG records are computed per card — the external pair's `0x00000681` + `0x00000701` and the 8GB die's single `0x00000681` are reproduced by this repository's computation, not copied constants. This repository has not walked the route on its own cards. Platform-side outcomes are treated as unverified.

## When FF row reading is unavailable

A missing or incomplete `ff_rows` counts as "not read" and no plan is emitted. Then:

- Card not idle: `FFROWS=0 sudo bash scripts/ffscan.sh` captures words only; once the card is idle, run `python3 -m ffcalc.capture --read-ff-rows -o cards/<uuid>.json`.
- Rows read externally: store them as a row file (one `<row> <value>` per line, decimal or `0x`, leading zeros allowed — snapshot keys copy directly; unburnt rows must be written as 0; `#` comments and dmesg prefixes are allowed), then `python -m ffcalc mergeff cards/<uuid>.json ffrows.txt` and re-run `scan` (or `gen --ffrows ffrows.txt`).

`mergeff` validates every row the snapshot already has before merging (rows 0–511, 32-bit values, no row with two values); any failure exits `FAIL:` without writing a byte. Saving is atomic: temporary file in the same directory, read-back validation, rename. Written-back `ff_rows` keys are zero-padded to 3 digits (`"000"`–`"511"`), so on-disk order is row order; old snapshots need no re-capture, the next `mergeff` rewrites them in place. Where an external row file and the snapshot disagree, the reading taken on the spot wins and the overwritten rows are printed.

## Exit codes and messages

| Message / command | rc | Meaning and next step |
|---|---|---|
| `FAIL: <snapshot path>: …` | 2 | snapshot untrustworthy (row number out of range, value wider than 32 bits, incomplete JSON, one row with two values). File untouched; fix and re-run, or re-capture |
| `REFUSED: ff_rows is empty / covers only …` (gen) | 2 | incomplete FF snapshot, no plan written; see "When FF row reading is unavailable" |
| `REFUSED: … clears FBP … that fbp_defective marks dead …` (gen) | 2 | target below the hard-row ceiling: hard-row bits are out of reach, shadow registers will follow the target, memory will not. Use `--allow-hard-floor` to proceed deliberately; measured consequences in `docs/BURNING_en.md` §13 |
| `REFUSED: this burn leaves the four FB disable words marking different FBP sets …` (gen) | 2 | the plan touches one of four FB words: a partition is lit while its FB fabric stays off, which is an impossible geometry (`fbp_disable` is one bit per FBP, the other three two bits per FBP, two spellings of one set). The message prints the four `--set`s. Pre-existing snapshot contradiction only warns: not this round's fault |
| `FAIL: no snapshot in this run carries factory rows …` (defmap) | 2 | snapshots contain option words only (a busy-card `FFROWS=0` reading); no factory rows, no discriminating power. Re-run with row-carrying snapshots or after `mergeff` adds rows |
| `FAIL: line N …` (rir) | 2 | RIR reading unparseable (row reading outside the 8 rows, two values on one line, too many rows). The slot count is load-bearing, so a half-read is refused |
| `SKIPPED (FF rows not read)` (scan table) | 1 | as above; dump saved, add rows and re-run |
| `STILL partial: N of 266 FF rows unknown` (mergeff) | 1 | row file incomplete (usually unburnt rows not written as 0) |
| verify `FAIL: …` | 1 | re-capture on the right card / check whether a defective word was burnt / add FF rows first |
| verify `OK: plan … belongs to card …` | 0 | may be burnt |
| burntool `REFUSED: …` | 1 | plan, snapshot or window conditions unmet; card not written |
| burntool `REFUSED: the plan's own analysis says it is incomplete (…)` | 1 | the plan was written by a `gen` that could not ask about a field family (`incomplete` in the plan file, `docs/BURNING_en.md` §14): `sim`/`verify` judge the records that exist and cannot see rows that were never generated, so this file is re-captured and regenerated, not burnt — `--allow-incomplete` burns it and logs that it was on request |
| `WARN: INCOMPLETE: this plan carries no RECONFIG record …` (gen) | 0 | the plan file is complete as written and says what it is missing; the counterpart of the `REFUSED` line above, see `docs/BURNING_en.md` §5 |
| burntool `ABORT: …` | 3 | controller lock-up / timeout / not authorized: stop all BAR0 reads → power-cycle the machine → re-enter the window and `CMD_SENSE` first (`docs/BURNING_en.md` §7). Resuming is safe |
| burntool `plan warning:` / `NOTICE: … fused device id …` | 0 | information, not an error: the plan rewrites the fused devid, so an A100 vBIOS is owed |
| `WARN: nvjpg_ofa_disable_bit146/bit371: OPT_*/STATUS_OPT_* not in this snapshot` | 0 | word pair missing, no row this round; re-capture and run `gen` (media bits are default anyway) |
| `WARN: row cost of the media-engine bits on this card: N extra FF row(s)` | 0 | this card's actual row cost this round; absent under `--no-mig` |
| `refusing to load the fuse probe` | 3 | compute process on the card (with `FFROWS=1`, the unlocker's keeper counts as one). Stop the load; `FORCE=1` accepts the risk |
| `insmod: … Resource temporarily unavailable` | — | normal: the probe prints and self-unloads with `return -EAGAIN` |

## FF record format

```
bits[4:0] = chain   bits[15:6] = 16-bit block number   bits[31:16] = new block value   (bit5 = 0 means FF)
```

Example: `0x0fe805c1` = chain1 / block23 / data `0x0fe8`. Within a chain a later record overrides an earlier one, so new records append after the card's last burnt row. The FF pool is rows 222–487, 266 rows; the upper bound comes from the card's own `IFF_RECORD(0x820050)=0x01fb01e8` (IFF window 488–507).

## How capture works

The target kernel refuses sysfs `resource0` mmap of the GPU BAR0 (BAR1/3 work), so the path is a kernel module generated by `samples/gen_probe_c.py` from `ffcalc/data/ga100-fuses.json`: `ioremap(bar0, PROBE_MAPLEN)` → `readl` over the whole table → optional `CMD_READ` for rows → `pr_info` → self-unload. `PROBE_MAPLEN` is derived from the largest offset in the table (currently `0x9a5000`, covering FB/HBM-side registers up to `0x9a3c7c`), and the module skips entries beyond the map: an MMIO read outside the mapping is a kernel OOPS on a driven card. The words channel performs zero writes; `capture.py` maps `O_RDONLY` + `ACCESS_READ` by default, and only `CMD_READ` and the burn paths request a writable mapping. `ffscan.sh` refuses `insmod` when a compute process is detected. The RIR macro (rows 0–7) is not in the readout table: selecting it writes bit1 of `FUSEDEBUG`, which would end zero-write, so RIR readings enter only as external data (the `rir` command). Raw log format:

```
FFPROBE <field name> <register physical address> <32bit value>   # fuse rows appear as ffrow.<row>
```

`ffcalc/ingest.py` groups by BAR0 prefix, restores option words and computes the fingerprint.

## Confirmed facts

- Three cards captured: two with 80 GiB potential (10 FBPs, 124 SM / 108 SM), one capped at 64 GiB (`defective 0x2d`). Every defective floor was read; the option word mapping agrees with the study data.
- Hard-row positions recomputed independently from these three snapshots (`defmap`, not transcribed): `fbp_defective` = row26 bit16..27, unique; `pes_defective` = row34 bit20..row36 bit11, unique; one offset each for `tpc_gpc2/4/5`; `gpc`/`tpc_gpc7` and `fbpa`/`fbio`/`rop_l2` mutual aliases. The rows whose two copies disagree are identical on all three dies (21 rows: 18, even 48–80, 84, 86, 94) while `CRC_STATUS` is still `0x55`: "every factory row has an equal copy" fails on those 21 rows.
- Clearing disable bits of defective FBPs, measured: `STATUS_OPT_FBP` follows `OPT_DISABLE` (reading matches the plan), capacity remains the hard ceiling, and GSP-RM stops at booter instruction fetch (`PTOP_GFW_BOOT=0x1`, `gsp_riscv_status=0`). A matching shadow reading is therefore not a success criterion for capacity plans.
- Full round trip of that experiment (`GPU-b6b9f653…`, `docs/BURNING_en.md` §13): with the shadow advertising 10 partitions and the silicon holding 8, the sense/latch sequence re-latched by `CMD_SENSE` cannot complete — `EFP_STATUS` 0→1 while `FUSECTRL` stays `0` (once `0xBADF510E`), macro half-complete, cleared only by full power removal; raising the wait limit from 2 s to 20 s made no difference. Root cause is geometry over-advertisement; the vBIOS step only decides whether the step happens to pass. This card happens to have a vBIOS one memory step lower, and that step happens to pass: with it installed the same SENSE completed, and 5 revert records (rows 330–334) restored factory geometry. Without a passing step there is no in-band recovery. **On core and memory stacks, do not enable modules the factory marked bad.**
- RIR: an external tool read this bench's 8 GB SKU card as rows 0–6 all `0xffffffff`, row7 `0xffff0923` (16 slots exhausted; `0x0923` is the factory record forcing 1 at `row18:bit8`, corroborated by that card's row18/row19 differing only in bit8). RIR is neither read nor written here; only the decoder is kept. The low/high half-word order of slot numbering is unsettled, so output always includes the raw row words.
- RECONFIG: the record values of both external readings are reproduced from the readings here, not copied constants (the A100 pair's `0x00000681` + `0x00000701`, the 8GB die's single `0x00000681`). GPC3/GPC4/GPC5/GPC7 positions are reading-backed; GPC0/GPC1/GPC2/GPC6 are the same stride extrapolated; bits whose equation does not close produce no row. The three bench snapshots predate the family entering the readout table, so `gen` reports them as "not read", and realization of the SM count was never measured here (`docs/BURNING_en.md` §14).
- Burn closed loop: one card, 17 records (rows 304–320), confirmed with `CMD_PROGRAM=2` (transient `0xE00C0000`), blank rows read 0, CRC recomputed automatically (still `0x55` after burning), cold boot `BOOT0=0x170000a1`, potential fully realized. Details and the assertion list in `docs/BURNING_en.md`.
- Current state of the two unlocked cards: complete 512-row snapshots, plan with 0 records, `IFF_RECORD=0x01fb01e8`, `CRC=0x55`, `EFP=1`, `DIS_PROGRAM=0`, `PRIV_MASK=PLM_FUSE_WDATA=0xffffffff`, `GFW_BOOT=0x3FF`.
- `DISABLE_GEN3_SPEED` in block39 has unsettled bit ownership (bit1 or bit9); both are cleared by default. Measured: Gen4 trains with both cleared and `MAGIC_BITS_D` changed only in bit25.
- 10 GB SKU per-FBP capacity is estimated at 4 GiB.
- FF row reading is built in: `ffprobe.ko` runs the `CMD_READ` pass by default (protocol as in ga100vfi; Python and C generated from one source in `ffcalc/ffmacro.py`). A busy controller aborts and keeps the rows read, and the tool refuses the plan as an incomplete read.

## Repository layout

```
ffcalc/optionmap.py    option word ↔ FF chain/bit mapping, FF/IFF row ranges
ffcalc/ffrecord.py     FF 32-bit record codec + chain replay
ffcalc/ffrows.py       FF row snapshot integrity + external row file parsing/merging
ffcalc/hardrows.py     factory hard-row field table + exhaustive solve from snapshots + per-FBP capacity folding
ffcalc/reconfig.py     attribution, record derivation and checking for the TPC equation's fourth term (chain1 blk24..28)
ffcalc/rir.py          RIR record codec and slot count (pure computation, never touches a card)
ffcalc/ffmacro.py      fused macro protocol (CMD_READ row read, sense/arm/program_row, IFF rehearsal, write-window predicate; Python and kernel C from one source)
ffcalc/burntool.py     assertion-driven burn CLI (status / burn / swiff)
ffcalc/analyze.py      potential analysis and runtime state
ffcalc/generate.py     plan generation (16-bit block merging, row allocation)
ffcalc/simulate.py     plan replay verification
ffcalc/ingest.py       probe log → UUID-keyed dump + fingerprint
ffcalc/capture.py      sysfs BAR0 capture (kernels that allow mapping; --read-ff-rows for rows)
ffcalc/data/ga100-fuses.json   register address table
samples/gen_probe_c.py         generates ffprobe.c from the address table
samples/build_sample.py        builds test sample snapshots
scripts/ffscan.sh              one-shot capture and analysis
docs/BURNING_en.md             burn procedure, measured register values, runtime state table (mirrors docs/BURNING.md)
tests/                         unittest, no external dependencies
```

## Test environment

Debian 12, kernel 6.18.x-trim, nvidia-open 610.x (with cmpunlocker's p2p and rebar fix patches). That kernel returns EINVAL for sysfs `resource0` mmap of the NVIDIA BAR0, so the kernel module is the default path; on other kernels try `ffcalc/capture.py` first.

## Data sources and acknowledgements

Register addresses and option word bit mapping come from the community study by [kate-land / ga100vfi](https://blog.kate.land/posts/using-voltage-glitching-to-unlock-the-a100/), not NVIDIA documentation. The `CMD_READ` row-reading flow (`FUSECTRL`/`FUSEADDR`/`FUSEDATA` offsets, IDLE criterion, timeouts, address restoration) follows its `gpu0-registers/gpu0-capture` implementation; see `ffcalc/ffmacro.py`. The media engines and MIG section also accepts a CMP 170HX floorsweep report (stock `nvidia-615srv-open` + `zagitta/gpu-unlock`, CC0); its functional-side conclusions were not reproduced and are flagged where used. The existence of hard rows, and `FUSEDEBUG` bit1 as the RIR read multiplexer, come from [ahnguyen17/ga100-fuse-re](https://github.com/ahnguyen17/ga100-fuse-re). The RIR record format, the burnt record `0x00950015`, and "8 GB SKU RIR is factory-full / 10 GB SKU all empty" come from [lixiangwuxian/170hx-rir-tool](https://github.com/lixiangwuxian/170hx-rir-tool) and [cmp.wiki](https://cmp.wiki) (Unlocks, RIR fuse burn, Fuses and floorsweep maps). The concrete hard-row coordinates do not depend on those sources: they are recomputed with `defmap` from this repository's three snapshots, and both agreements and excesses are recorded in "Hard rows and RIR". On the RIR side, nothing was ever written here and the macro was never read.

## License

MIT (see LICENSE).
