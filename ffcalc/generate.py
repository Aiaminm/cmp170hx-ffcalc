from . import ffrecord, ffrows, hardrows, reconfig
from .analyze import analyze, replay_blocks, used_ff_rows
from .optionmap import (A100_DEVID, A100_DEVID_B, A100_KEYS, A100_MAGIC_D,
                        A100_TARGETS, BY_KEY, CMP_DEVID,
                        DEVID_KEYS, ENGINE_KEYS, ENGINE_PAIR_KEYS, FIELDS,
                        FF_ROW_MAX, FF_ROW_MIN, RECONFIG_BLOCKS, RECONFIG_KEYS,
                        block_mask, expand_keys, get_bits, set_bits)

# What the fused-device-id rewrite means, said out loud in every plan that
# carries it: it is the one burn that changes what the card *is*, and it drags
# an invasive vBIOS flash in with it. The two records come from a community
# conversion report -- this repo has never walked the path on its own card, so
# the warning says "reported", not "verified".
A100_ID_WARNINGS = (
    "pcie_devida/pcie_devidb: rewrites the FUSED device id 0x%04x -> 0x%04x "
    "and its VF half -> 0x%04x (chain2 blk37/38 -> 0x%04x/0x%04x; the "
    "conversion report burned DEVIDA and left the VF half out, and neither "
    "half is reproduced on our own card yet). From the next "
    "cold boot the chip itself is 10de:%04x: lspci, the driver and the vBIOS "
    "boot gate all see an A100, so the card needs an A100 80GB PCIe vBIOS in "
    "its SPI rom to come up (nvflash --save the CMP rom first, only your own "
    "dump counts). Full capability + Gen4 do NOT need this: the default plan "
    "already gives them"
    % (CMP_DEVID, A100_DEVID, A100_DEVID_B, A100_DEVID << 1,
       A100_DEVID_B << 1, A100_DEVID),
    "pcie_devida/pcie_devidb: this plan adds an invasive step on top of the "
    "fuse burn -- a vBIOS flash. Fused as an A100 while the rom is still the "
    "CMP one, the id mismatch keeps the card from initialising, and if the "
    "platform then fails to POST there is no in-band way back (no driver, no "
    "nvflash): CH341A + SOP8 clip on the SPI rom is the only recovery, so do "
    "not burn these rows without it. The platform BIOS must map a 128 GiB "
    "64-bit prefetchable BAR1 (Above 4G Decoding on, CSM off, Re-Size BAR on, "
    "MMIO High Size >= 128G); the judgement is the MMIO window, not how new "
    "the board is",
    "pcie_devida/pcie_devidb: the id can be pointed at another value by a "
    "later chain-2 record (later records win), but only while the card still "
    "boots into a burn window",
    # The part people forget: the unlocker's overrides are gated on the OLD id,
    # so changing the identity switches them off. Everything listed here is
    # measured on this bench, not inferred (README's A100 section and
    # docs/BURNING.md section 10 carry the readings).
    "pcie_devida/pcie_devidb: the host-side unlocker applies its overrides only "
    "when the PCI device id reads 0x%04x/0x%04x, so from the first cold boot as "
    "0x%04x that whole layer stops -- what that costs, item by item. Compute "
    "block rate: the eight selects FFMA / FMLA16 / FMLA32 / IMLA0-4 fall back to "
    "the fuse (0x5, 1/32 rate), and FP64 IS NOT part of that item -- it has its "
    "own select (ss_dp), whose undo bit is a column fuse no FF record reaches, so "
    "the two rows this plan burns do not cover it and it keeps needing the SS1 dp "
    "override like the rest of the list. Memory size is not a loss item either: "
    "CFG1/LMR are written inside the same gated step, but both cards here read "
    "81920 MiB, so the wide mapping does not depend on that step. Per-GPC "
    "SM_RECONFIG stops being written (0x820a40+gpc*4 back to 0), so the fused "
    "fourth term of the TPC status equation starts counting on its own; that "
    "term is a Chain-1 byte (docs/BURNING.md section 14), so unlike FP64 and ECC "
    "it is burnable -- what this card's own readout says about it and what this "
    "plan does about it is the [RECONFIG] section plus the warning below this "
    "one. And DRAM "
    "ECC stops being enabled for the boot (ECC_CTRL is written by that step; "
    "OPT_ECC_EN is fused 0 and the bit lives in a hard row). None of this is "
    "reversed by the vBIOS flash. Two of these items are payable by an FF record "
    "and which of them THIS plan pays is the next warning; the rest is not "
    "reachable from an FF record: either widen the unlocker's id gate to the new "
    "id or accept an A100 with throttled FP64 and no ECC"
    % (CMP_DEVID, 0x2082, A100_DEVID),
)

# The one part of that bill an FF record can pay, said from the plan's own rows
# rather than from the default scope: both items are in the default plan because
# they are the card's own business and not the identity's, so a plan that took one
# out with --skip has not removed it from the bill, it has only moved it back onto
# the operator's side of it. An --a100 plan that says "these rows handle it" when
# its own --skip removed them is the contradiction this warning exists to avoid.
A100_BILL_WARNING = (
    "pcie_devida/pcie_devidb: of the two items above an FF record can pay, this "
    "plan carries %s%s."
)

#: Said only when the plan actually owes something: the reason leaving one of the
#: two out is not free, which a plan that carries both does not have to hear.
A100_BILL_DEBT = (
    " Both are in the default plan on purpose: the boot that presents the new id "
    "is the boot that stops the host-side write that was covering for them, so "
    "what this plan leaves out is paid in SMs or in rate from that boot"
)

# --a100 rewrites the whole PCIe capability declaration word along with the id:
# someone paying the vBIOS price to look like an A100 wants the full A100
# declaration too, not a half-converted word that still carries CMP-era bits.
# That is our reasoning, not the community report's -- the conversion they
# describe leaves MAGIC_BITS_D alone, and nobody has read the word off a real
# A100 -- so it warns, and says how to check the value. It is not part of
# A100_ID_WARNINGS because --set magic_d=HEX can reach it without --a100.
A100_MAGIC_WARNING = (
    "magic_d -> 0x%08x: MAGIC_BITS_D is a PCIe capability declaration word "
    "(bit25 = 'no Gen4'), so rewriting it changes what the link may claim, "
    "not anything measured. Clearing bit25 alone is already enough to run "
    "Gen4, and the community conversion report does not touch this word at "
    "all; it is rewritten here because a card that takes an A100 id should "
    "not go on declaring CMP-era capability next to it. Any whole-word value, "
    "0x%08x included, is an EXPERIMENTAL guess nobody has read off a real "
    "A100: check it against one (BAR0 0x820520) first, or --skip magic_d to "
    "burn only what the report actually did"
)

# The two records that clear the compute rate selects are in the default plan (see
# the note on the field), so the plan says what they cover and what they do not.
RATE_WARNING = (
    "rate_select -> 0: two rows, chain2 blk78 whole and blk79's low byte, clear "
    "the eight compute-block rate selects (FFMA / FMLA16 / FMLA32 / IMLA0-4), "
    "which read the 1/32 slot (0x5) on every unburnt die this repo has read. "
    "After this the blocks run at what the fuse says rather than at what the "
    "host-side override says for one boot, so these two rows are the persistent "
    "form of feat_ovr_sm_spd_0 -- and they are not the whole rate story: FP64's "
    "own select is a column fuse no FF record reaches, so ss_dp stays where it is. "
    "blk79's high byte is die-private and stays put, which is why the record "
    "value is computed per card (docs/BURNING.md section 8). While the unlocker "
    "runs this changes no measured number -- its override already says full speed "
    "-- and what it buys is that no boot depends on that step any more; "
    "--skip rate_select keeps paying it (docs/BURNING.md section 8)"
)


# The Chain-1 floorsweep bits on the media engines are part of the default plan;
# `--no-mig` leaves them fused. Everything the operator needs in order to agree to
# those rows, in the order the questions come: what the bits are, what comes out of
# burning them, and what this does not prove. The row cost is not asserted here --
# it depends on which blocks this card's plan already rewrites, so it is computed
# per plan and appended below. The long version is the "媒体引擎与 MIG" section of
# README.
MIG_WARNINGS = (
    "nvdec_disable/nvjpg_ofa_disable_bit146/bit371: these are Chain-1 (TOP_FS) "

    "floorsweep bits, not a driver check for 10de:20c2 and not a VBIOS lock. "
    "That the units are really here is read out, not assumed: this snapshot has "
    "STATUS_OPT_* == OPT_DISABLE for them, and hardware computes STATUS_OPT = "
    "OPT_DISABLE | OPT_DEFECTIVE, so that equality means every unit exists with "
    "no defects (on the community card the same clear made every NVDEC/NVJPG/"
    "OFA slot show up in NV_PTOP_DEVICE_INFO2). The volatile route for these "
    "floorsweep bits is inert on datacenter GA100: FUSE_EN_SW_OVERRIDE (0x820040) "
    "= 0, and writes to the override/option words "
    "(CTRL_OPT_NVJPG 0x82080c, CTRL_OPT_NVDEC 0x820824, CTRL_OPT_SYS_PIPE "
    "0x820a30, OPT_NVDEC_DISABLE 0x820378, OPT_SYS_PIPE_DISABLE 0x8203a4) never "
    "moved STATUS_OPT_*, even inside the burn window. (That is this route only: "
    "the 0x8238xx feature-override island -- compute rate, ECC, FB geometry -- is "
    "a separate mechanism and is written every boot.) Burning an FF record is "
    "the only lever for these bits",
    "what this buys: 5x NVDEC hardware decode (H264/HEVC/VP9/MPEG2/JPEG; no "
    "AV1, GA100's NVDEC predates the GA10x AV1 block), NVJPG0 hardware JPEG "
    "decode, OFA0 optical flow (NvOF API 5.0), and real multi-instance MIG -- "
    "with sys_pipe_disable=0, which the default plan already burns, the 8 "
    "SYS_PIPEs give 8g/4g/2g/1g profiles instead of the single non-"
    "partitionable 1g that un-burnt cards show",
    "what this does NOT prove: which of bit146/bit371 is NVJPG and which is "
    "OFA (both are cleared, as with the two unresolved DISABLE_GEN3_SPEED "
    "bits; separating them takes a bus reset between the two rows on a second "
    "card), and nothing here touches ECC. AV1 is architecturally absent, not "
    "fuse-gated. The functional side (5/5 concurrent CUVID sessions, "
    "nvjpegDecode HARDWARE, NvOF API 5.0, 8-way `mig -lgip`) comes from an "
    "external card report -- nothing on THIS card has run it yet. After "
    "toggling MIG mode (`nvidia-smi -mig 1/-mig 0`) REBOOT before using MIG: "
    "the in-driver FLR resets the FB geometry back to 8192 MiB until "
    "gpu_unlock restores it from initramfs, and live slices silently shrink to "
    "1g.1gb",
)


# The fourth term of the TPC status equation, said out loud in every plan that
# carries a piece of it: this is the only burn family here whose *value* is a
# property of this card's silicon rather than a target someone chose, and the SMs
# it protects stay invisible while the host-side write cancels the term. The
# readings behind it are docs/BURNING.md section 14.
RECONFIG_WARNING = (
    "tpc_reconfig_gpc0..7 (Chain-1 blk24..28): the fused half of the fourth term "
    "of the TPC status equation. Hardware computes STATUS_OPT_TPC_GPCn "
    "(0x820c38+4n) = OPT_TPC_GPCn_DISABLE | TPC_GPCn_DEFECTIVE | CTRL_OPT | "
    "(OPT_TPC_RECONFIG (0x820788+4n) & ~SM_RECONFIG_OVR (0x820a40+4n)), so a card "
    "can run below the SM ceiling the DISABLE/DEFECTIVE words allow and a Chain-1 "
    "record is the only FF lever on that fourth term. Nothing is copied here: a "
    "bit is planned where this snapshot's Chain-1 byte and that GPC's 0x820788 "
    "register agree and that GPC's status word admits it -- or is blocked from "
    "admitting it by SM_RECONFIG_OVR or by the GPC being switched off, and those "
    "two cases are booked as insurance and named per GPC in the [RECONFIG] "
    "section, so the record value differs per card the way the die's own defects "
    "do"
)

# Said once more, differently, when this card's term is being cancelled right now by
# that host-side write: the SMs these rows protect are invisible today, and an
# operator who compares nvidia-smi before and after the burn must not read that as a
# failed burn.
RECONFIG_OVR_WARNING = (
    "tpc_reconfig_gpc0..7: this card reads %s SMs today only because the host-side "
    "unlocker writes SM_RECONFIG_OVR (0x820a40+4*gpc) to 0xff, and it gates that "
    "write on the PCI id being 0x%04x/0x%04x. In any boot without that write these "
    "bytes disable TPCs again and the card comes up short of its own fuse ceiling -- "
    "the external reading of 2026-12-03 is two converted A100s at 118 live SMs "
    "against a ceiling of 122, the missing 4 SMs exactly their Chain-1 blk26/blk28 "
    "RECONFIG bytes -- so these rows buy that ceiling, not a number visible today. "
    "Compare the SM count against the plan's own [RECONFIG] section, not against "
    "today's nvidia-smi"
)

# The one sentence of the above that only holds when this plan also rewrites the id:
# then the boot that stops the cancelling write is the next one, and the rows and the
# id change have to be in the same round. The number is what this plan's own records
# cover, not the SM difference it makes today: under a live OVR that difference is 0
# by construction, and the point of the sentence is what those rows protect.
RECONFIG_ID_WARNING = (
    "tpc_reconfig_gpc0..7: this plan also takes the device id to 0x%04x, and the "
    "unlocker gates that cancelling write on 0x%04x/0x%04x, so the first cold boot "
    "after this one is the boot where these bytes start counting: the RECONFIG rows "
    "in this plan are what stands between this card and %d SM(s) of that boot's "
    "disable, which is why they belong in the same window as the id rows"
)


def plan(dump, only=None, skip=(), overrides=None, a100=False, mig=True,
         allow_hard_floor=False):
    """The burn order for one snapshot: records, targets, analysis, warnings.

    This dict is what `gen` writes and `burntool burn` reads, so everything the
    decision needs is inside it: the RECONFIG view narrowed to these records, the
    row cost of each one, and `incomplete` -- the families this snapshot could not
    be asked about, which no offline check of the records that ARE here can show.
    """
    # Without a complete FF-row snapshot we cannot know which rows are
    # occupied or what the current block values are; refuse rather than
    # append records onto already-burnt rows.
    ffrows.require(dump, "generate a burn plan")
    # Family names count as their members here too, so a programmatic caller and
    # the CLI agree about what `--skip tpc_reconfig` means.
    only = set(expand_keys(only)) if only else None
    skip = set(expand_keys(skip))
    # --a100 adds targets below; copy first so a caller's dict (and a re-used
    # overrides dict) is never rewritten by planning a card.
    overrides = dict(overrides or {})
    mig_keys = ()
    # The compute rate selects and the per-GPC RECONFIG bytes are in the default
    # scope. Both are the fused half of a state the host-side unlocker holds open
    # with a volatile write it performs every boot (`feat_ovr_sm_spd_0/1` for the
    # rate, `SM_RECONFIG_OVR` 0x820a40+gpc*4 for the TPC disables), and that write
    # is gated on the card answering to 0x20c2/0x2082 -- so it is the card's own
    # situation either way, and an identity change only decides when the host-side
    # stand-in stops covering for the fuse. Both families cost rows, so `--skip`
    # opts out of each one exactly as it does for any other field.
    if "rate_select" not in skip and (only is None or "rate_select" in only):
        overrides.setdefault("rate_select", 0)
    reconfig_keys = tuple(key for key in RECONFIG_KEYS
                          if key not in skip and (only is None or key in only))
    if a100:
        # Community-reported path: the boot gate that refuses an A100 vBIOS
        # compares the *fused* device id with the rom's, so the conversion burns
        # a real A100 80GB PCIe's id pair (DEVIDA 0x20b5, VF half 0x20f5) and
        # then flashes that SKU's vBIOS -- the rom itself stays byte-identical to
        # stock. We have not walked it on our own card, hence the warnings below.
        #
        # MAGIC_BITS_D is added on top: the word states what the link may
        # claim, and a card that goes as far as a new identity should not keep
        # declaring CMP-only capability next to an A100 id. Not in the
        # conversion report, hence its own warning.
        #
        # --skip/--only are respected here, not just downstream: a target named
        # without any record behind it would leave `sim` reporting an unfilled
        # target for a field this plan was told to leave alone.
        for key in A100_KEYS:
            if key in skip or (only is not None and key not in only):
                continue
            overrides.setdefault(key, A100_TARGETS[key])
    if mig:
        # The media-engine floorsweep bits (chain1 blk8[15:11], blk9[2],
        # blk23[3]) are in the plan unless this is `--no-mig`. Nothing else in
        # this tool touches them, and without a STATUS_OPT_* readout
        # resolve_targets() refuses them outright: see MIG_WARNINGS and the
        # field comments in optionmap.py. Honored here rather than as an
        # override, so --skip/--only still decide: a target with no record
        # behind it would leave `sim` reporting an unfilled field this plan was
        # told to leave alone.
        mig_keys = tuple(key for key in ENGINE_KEYS
                         if key not in skip and (only is None or key in only))
    # `--set tpc_reconfig_gpcN=...` names a byte explicitly, which is exactly as
    # binding as the default request and gets the same proof applied to its value.
    reconfig_keys = tuple(sorted(set(reconfig_keys) | set(
        key for key in overrides if key in RECONFIG_KEYS)))
    rep = analyze(dump, overrides, mig_keys=mig_keys,
                  reconfig_keys=reconfig_keys)
    targets = rep["targets"]
    warnings = list(rep["warnings"])
    words = dump["option_words"]

    # Clearing the disable bit of a block the factory marked dead is not an
    # ambitious plan, it is a different kind of failure: the shadow registers
    # follow OPT_DISABLE, so the readout agrees with the plan, while the block
    # stays dead and (measured on this bench's 8 GB card, where fbp_disable
    # equals fbp_defective at 0x2d) GSP-RM never gets past the booter's
    # instruction fetch. *_DEFECTIVE sits in the hard rows, outside the FF
    # address space, so no record in this plan can overrule it -- an RIR record
    # could, and an 8 GB SKU card was read out with no free RIR slot to put one
    # in. Refusing beats emitting a plan whose own analysis section then reports
    # a capacity the burn cannot deliver.
    hard = rep["hard"]
    below = [k for k in hard["beyond"]
             if targets.get(k) != words.get(k)]
    if below and not allow_hard_floor:
        def why(k):
            """One line per offending field: the mask, and where it lives."""
            defect = BY_KEY[k].defect_key or k
            field = hardrows.HARD_BY_KEY.get(defect)
            where = (", ".join(hardrows.coord(o, hardrows.WIDTHS[defect])
                               for o in field.offsets)
                     if field and field.offsets else
                     "a position no sample here pins down")
            return "%s -> 0x%x while %s reads 0x%x (%s)" % (
                k, targets[k], defect, words.get(defect, 0), where)
        raise hardrows.BeyondHardFloor(
            "the plan asks for a state the hard rows forbid (%s). *_DEFECTIVE is "
            "a hard-row mask, outside the FF address space, so no record here "
            "reaches it: the burn would move the shadow registers and not the "
            "silicon -- measured on fbp_disable, STATUS_OPT_FBP followed the "
            "target while the card kept its ceiling, and GSP-RM stopped at "
            "PTOP_GFW_BOOT=0x1 with gsp_riscv_status=0. Hard ceiling: %s. Only an "
            "RIR record overrules a hard row, and an 8 GB SKU card of this bench "
            "reads 0 of 16 free slots; --allow-hard-floor says this is a "
            "deliberate experiment"
            % ("; ".join(why(k) for k in below),
               ("%d GiB (%d FBP)" % (hard["ceiling_gib"], hard["ceiling_fbp"])
                if hard["ceiling_gib"] is not None else "unknown")))

    # Whether the four FB disable words still mark one FBP set after this burn is
    # judged below, once it is known which fields the plan actually burns.
    fb_now = hardrows.disable_consistency(words)

    base = {c: dict(b) for c, b in replay_blocks(dump).items()}
    pending = {c: dict(b) for c, b in base.items()}
    # The same replay with the media-engine bits left alone: what this plan
    # would have written anyway. Those bits cost a row only where they change a
    # block this baseline does not already touch, which is the difference
    # between "clearing NVDEC is free" (chain1 blk8 is being rewritten for
    # gpc/fbpa regardless) and "clearing NVDEC costs a row".
    baseline = {c: dict(b) for c, b in base.items()}
    selected = []

    for f in FIELDS:
        if not f.burnable or f.key in skip or f.key not in targets:
            continue
        if only is not None and f.key not in only:
            continue
        cur = get_bits(pending, f.chain, f.bit, f.width)
        tgt = targets[f.key]
        if cur == tgt:
            continue
        set_bits(pending.setdefault(f.chain, {}), f.bit, f.width, tgt)
        if f.key not in ENGINE_KEYS:
            set_bits(baseline.setdefault(f.chain, {}), f.bit, f.width, tgt)
        selected.append(f)

    def touched(state):
        return set((chain, blk) for chain, blocks in state.items()
                   for blk, value in blocks.items()
                   if value != base.get(chain, {}).get(blk, 0))

    extra_rows = sorted(touched(pending) - touched(baseline))

    used = set(used_ff_rows(dump))
    next_row = (max(used) + 1) if used else FF_ROW_MIN
    records = []
    for chain in sorted(pending):
        for blk in sorted(pending[chain]):
            old = base.get(chain, {}).get(blk, 0)
            new = pending[chain][blk]
            if old == new:
                continue
            if next_row > FF_ROW_MAX:
                raise RuntimeError("ran out of free FF rows")
            why = [f.key for f in selected
                   if f.chain == chain and
                   (old ^ new) & block_mask(f, blk)]
            records.append({
                "row": next_row, "chain": chain, "block": blk,
                "old": "0x%04x" % old, "new": "0x%04x" % new,
                "record": "0x%08x" % ffrecord.encode(chain, blk, new),
                "fields": why,
            })
            next_row += 1

    # Say what the identity rows in this plan actually do -- a plan file is a
    # burn order, and whoever executes it must not have to know the history.
    in_plan = {key for rec in records for key in rec["fields"]}

    # The other way FB geometry can be wrong, and the one that has nothing to do
    # with defects: the four disable words are four encodings of one decision
    # (``fbp_disable`` one bit per FBP, the other three two bits per FBP), and on
    # every die here they carry the same set, factory and post-burn. A plan that
    # moves one word and leaves the other three behind switches a partition on
    # while its FB fabric stays off -- a geometry the boot walk tries to walk and
    # the hardware cannot present. Judged against what this plan burns, not against
    # what it merely targets: ``--only`` and ``--skip`` leave targets with no
    # record behind, and the card ends up in the state the records describe.
    # Refused when this burn is what breaks the property; a snapshot that arrived
    # already inconsistent gets analyze()'s warning and no refusal, because no FF
    # record un-burns the word somebody left behind, and the plan in hand may be
    # the one that fixes it.
    fb_after = hardrows.disable_consistency(dict(
        words, **dict((k, targets[k]) for k in in_plan
                      if k in hardrows.FB_DISABLE_WORDS)))
    if fb_now.get("consistent") and not fb_after["consistent"]:
        want24 = hardrows.expand_per_fbp(fb_after["reference"])
        raise hardrows.InconsistentFbWords(
            "this burn leaves the four FB disable words marking different FBP sets "
            "(%s). They carry one judgement, in two encodings: the set 0x%x is "
            "0x%x in fbpa/fbio/rop_l2, so name all four in one round (--set "
            "fbp_disable=0x%x --set fbpa_disable=0x%x --set fbio_disable=0x%x "
            "--set rop_l2_disable=0x%x), or move none of them. A partition "
            "declared live with its FB fabric still off is no smaller "
            "framebuffer, it is a geometry nothing can walk: measured on this "
            "bench's 8 GB card, the shadow words read the target and GSP-RM "
            "stopped at PTOP_GFW_BOOT=0x1 with gsp_riscv_status=0"
            % (hardrows.fmt_fbp_sets(fb_after["sets"]), fb_after["reference"],
               want24, fb_after["reference"], want24, want24, want24))
    ids_in_plan = [key for key in DEVID_KEYS if key in in_plan]
    if ids_in_plan:
        warnings.extend(A100_ID_WARNINGS)
        # Which of the two FF-payable items THIS plan pays. Both are in the default
        # scope, so this is normally "both"; it is said from the plan's own rows
        # because `--skip` can take either out, and a bill warning that then still
        # claims them is worse than no warning.
        paid, owed = [], []
        if "rate_select" in in_plan:
            paid.append("the two compute rate records")
        elif rep["current"].get("rate_select"):
            owed.append("the 1/32 rate it falls back to")
        if [key for key in RECONFIG_KEYS if key in in_plan]:
            paid.append("this card's own RECONFIG records")
        elif rep["reconfig"]["read"] and rep["reconfig"]["keys"]:
            owed.append("%d SM(s) of fused RECONFIG disable"
                        % rep["reconfig"]["counts"]["sm_clearable"])
        bill = A100_BILL_WARNING % (" and ".join(paid) or "neither of the two",
                                    ("" if not owed else
                                     ", and what it leaves unfused here is "
                                     + " and ".join(owed)))
        warnings.append(bill + (A100_BILL_DEBT if owed else ""))
        for key in ids_in_plan:
            # A card that already answers to 0x20c2 replays it from its FF
            # records. When it does not, `old` is not the id in use, and the
            # operator should hear that from the plan rather than conclude the
            # fuse register was lying.
            live = words.get(key)
            if live is not None and rep["current"].get(key) != live:
                replayed = rep["current"].get(key, 0)
                warnings.append(
                    "%s: this snapshot replays 0x%04x while the fuse register "
                    "reads 0x%04x, so the planned old value is not the id the "
                    "card answers to today (the id can live in rows this "
                    "readout does not cover); the record replaces the whole "
                    "block either way" % (key, replayed, live))
        if len(ids_in_plan) == 1:
            warnings.append(
                "only %s is rewritten here: the two halves of the id are meant "
                "to agree, and which one the boot gate reads is not documented. "
                "Opening a burn window is the expensive part of this procedure "
                "(power sequence and timing, not the record count), so splitting "
                "the two halves pays that cost twice and leaves the card in an "
                "id-inconsistent state in between: burn both in the same window "
                "unless you know why you are not" % ids_in_plan[0])
    if "magic_d" in in_plan:
        # Whoever burns this word, from --a100 or an explicit --set, has to
        # know the value is a guess and what the cheaper alternative was.
        warnings.append(A100_MAGIC_WARNING % (targets["magic_d"],
                                             A100_MAGIC_D))
    if "rate_select" in in_plan:
        # The two rows are cheap; what the operator has to know is what they do
        # and do not cover, and that after this the fuse, not the driver, is
        # what decides the rate.
        warnings.append(RATE_WARNING)
    elif rep["current"].get("rate_select"):
        # Only worth saying when there is something to lose: on a die whose
        # blk78/79 are already cleared (or absent) the fuse already says "no
        # throttle" and skipping changes nothing. This is a default-scope field, so
        # the warning does not need an identity change in the plan to be true: what
        # costs the rate is any boot without the host-side write.
        msg = ("rate_select skipped: this card's fused selects read 0x%06x, the "
               "1/32 slot on every unburnt die this repo has read. The host-side "
               "override (feat_ovr_sm_spd_0/1) hides that today, and it is gated on "
               "the PCI id being 0x%04x/0x%04x, so in any boot where that write is "
               "absent -- no unlocker running, or a device id its gate does not "
               "match -- the eight selects in chain2 blk78/79 decide again and the "
               "blocks run at 1/32"
               % (rep["current"]["rate_select"], CMP_DEVID, 0x2082))
        if ids_in_plan:
            msg += ("; this plan does change the fused id, so that boot is the next "
                    "cold boot")
        warnings.append(msg)

    # Same reasoning for the media-engine rows: the plan file is a burn order,
    # and these three bits are the only ones in here whose payoff is not
    # already visible in the FB/SM numbers above.
    engines_in_plan = [key for key in ENGINE_KEYS if key in in_plan]
    if engines_in_plan:
        warnings.extend(MIG_WARNINGS)
        # "Free" only means "rides in a block this plan already rewrites", and
        # whether that happens is a property of THIS plan: on a card whose
        # capability records are burnt already, chain1 blk8/blk23 hold nothing
        # else and every engine bit has to carry its own row. Measured on our
        # own two cards, both already unlocked: 3 rows, not the 1 a fresh card
        # taking the whole default plan in one round pays.
        engine_blocks = set((f.chain, f.bit // 16) for f in FIELDS
                            if f.key in ENGINE_KEYS and f.key in in_plan)
        free = sorted(engine_blocks & touched(baseline))
        if extra_rows:
            msg = ("row cost of the media-engine bits on this card (--no-mig "
                   "leaves them fused): %d extra FF row(s) (%s)"
                   % (len(extra_rows),
                      ", ".join("chain%d blk%d" % t for t in extra_rows)))
            if free:
                warnings.append(
                    msg + "; the rest rode along in %s, blocks this plan "
                    "rewrites anyway" % ", ".join(
                        "chain%d blk%d" % t for t in free))
            else:
                warnings.append(
                    msg + ": nothing else in this plan touches those blocks, so "
                    "each engine bit carries its own row. That is the price of "
                    "a later add-on round -- FF rows are finite and every "
                    "already-written block has to be rewritten, which is why "
                    "clearing these bits in the same round as the capability "
                    "records is the cheap moment")
        else:
            warnings.append(
                "row cost of the media-engine bits on this card: 0 extra rows, "
                "every engine bit here sits in a block the plan already rewrites "
                "(the cheap moment; --no-mig would skip them entirely)")
        pair = [key for key in ENGINE_PAIR_KEYS if key in in_plan]
        if len(pair) == 1:
            warnings.append(
                "only %s of the NVJPG/OFA pair is being cleared: which engine "
                "comes out depends on which one that bit belongs to, and that "
                "mapping is exactly the part nobody has separated yet -- "
                "clearing both together is what the community card did and the "
                "only combination with a functional proof behind it"
                % pair[0])
        if targets.get("sys_pipe_disable"):
            warnings.append(
                "8-way MIG also needs sys_pipe_disable=0, which this plan "
                "leaves at 0x%x: with one SYS_PIPE, MIG stays a single "
                "non-partitionable 1g instance, so the DEC/JPEG/OFA units "
                "cleared here stay unreachable from any slice"
                % targets["sys_pipe_disable"])

    # The RECONFIG rows are part of the default plan (see the note on the family in
    # optionmap.py), so they are explained wherever they show up -- and the row cost
    # is worth naming, because blk24..28 hold nothing else and every one of these
    # blocks carries its own row. The notes are written from the plan's OWN records:
    # --only/--skip can carry less of the family than the card justifies, and a burn
    # order that quotes a record it does not contain stops being checkable
    # (docs/BURNING.md section 14).
    reconfig_full = rep["reconfig"]
    reconfig_in_plan = [key for key in RECONFIG_KEYS if key in in_plan]
    if reconfig_in_plan:
        cleared = {}
        for rec in records:
            if rec["chain"] == reconfig.CHAIN and rec["block"] in RECONFIG_BLOCKS:
                old, new = int(rec["old"], 0), int(rec["new"], 0)
                cleared[rec["block"]] = ((cleared.get(rec["block"], 0)
                                          | ((old ^ new) & ~new)) & 0xffff)
        reconfig_rc = reconfig.planned_view(reconfig_full, cleared)
        warnings.append(RECONFIG_WARNING)
        warnings.extend(reconfig.plan_notes(reconfig_rc, reconfig_in_plan))
        if reconfig_rc["sm_now"] is not None:
            if reconfig_rc["counts"]["tpcs_masked"]:
                warnings.append(RECONFIG_OVR_WARNING
                                % (reconfig_rc["sm_now"], CMP_DEVID, 0x2082))
                if ids_in_plan:
                    warnings.append(RECONFIG_ID_WARNING
                                    % (A100_DEVID, CMP_DEVID, 0x2082,
                                       reconfig_rc["counts"]["sm_clearable"]))
            else:
                # Nothing is masking this card's byte: the SMs are missing today, so
                # the rows pay off at the next cold boot on their own -- no identity
                # change involved and none needed.
                msg = ("tpc_reconfig_gpc0..7: this card's own status words apply "
                       "the disable right now (no SM_RECONFIG_OVR masking it), so "
                       "these rows take %s SM(s) back at the next cold boot"
                       % reconfig_rc["sm_gain"])
                if ids_in_plan:
                    msg += ("; the identity change in this plan only removes the one "
                            "mechanism that could have hidden the difference")
                warnings.append(msg)
        # One row per affected block, always: blk24..28 hold these eight bytes and
        # nothing else the tool knows how to name, so no other record in this plan
        # can carry a RECONFIG bit along for free -- the byte that already reads 0
        # is the only case that costs no row, and that one is not planned at all.
        rows = len(reconfig_rc["blocks"])
        if rows:
            warnings.append(
                "row cost of the RECONFIG clear on this card: %d FF row(s), one "
                "per Chain-1 block whose byte this card's readout explains "
                "(%s); blk24..28 carry no other field this plan moves, so nothing "
                "rides along for free"
                % (rows, ", ".join("chain1 blk%d -> %s"
                                   % (b["block"], b["record"])
                                   for b in reconfig_rc["blocks"])))
    elif reconfig_full["read"] and reconfig_full["keys"]:
        # The family is in the default scope and this plan opted out (--skip
        # tpc_reconfig, or --only'd down to nothing) while this card's own readout
        # justifies records: the same argument as rate_select's --skip warning, with
        # this card's own numbers, and sharper when an id change is in the plan too.
        msg = ("tpc_reconfig skipped: this card's own readout justifies %d RECONFIG "
               "clear(s) (%s) and this plan carries none of them. Those bytes stand "
               "between this die and %d SM(s) in any boot without the host-side write "
               "of SM_RECONFIG_OVR (0x820a40+4*gpc) -- which is any boot with no "
               "unlocker running; see the [RECONFIG] section of `report` for which "
               "GPCs"
               % (len(reconfig_full["keys"]), ", ".join(reconfig_full["keys"]),
                  reconfig_full["counts"]["sm_clearable"]))
        if ids_in_plan:
            msg += ("; this plan does rewrite the device id, which is exactly what "
                    "stops that write, so the boot that starts paying for this is "
                    "the next cold boot")
        warnings.append(msg)
    analysis_reconfig = (reconfig_rc if reconfig_in_plan else reconfig_full)

    # A plan whose own analysis could not look at a whole family is a candidate for
    # re-capturing, not a burn order -- and nothing downstream would say so. `sim`
    # re-checks the records that exist; records that were never generated are not
    # wrong, so a plan missing the RECONFIG rows simulated and verified with rc=0 on
    # 2026-12-03 and came within one `YES` of being burnt that way. The marker is
    # written into the plan file, where :func:`ffcalc.burntool.cmd_burn` refuses it
    # unless `--allow-incomplete` says the gap is deliberate.
    #
    # What counts is the tool being unable to look, not the operator declining to
    # ask: `--skip tpc_reconfig` or a narrowed `--only` leaves `reconfig_keys` empty
    # and is a decision with its own warning above, not an incomplete readout.
    incomplete = []
    if reconfig_keys and not reconfig_full["read"]:
        incomplete.append("reconfig: %s" % reconfig_full["reason"])
        warnings.append(
            "INCOMPLETE: this plan carries no RECONFIG record because the readout "
            "refused -- %s. `sim` and `verify` check the records that are here and "
            "cannot see ones that were never generated, so do not read a clean "
            "verification as a complete plan: re-capture the snapshot and "
            "regenerate, or say the gap is intended with `burntool burn "
            "--allow-incomplete`" % reconfig_full["reason"])

    return {
        "sku": dump["sku"],
        "source": dump["source"],
        "uuid": dump.get("uuid"),
        "fingerprint": dump.get("fingerprint"),
        "burn": records,
        "targets": {k: "0x%x" % v for k, v in targets.items()},
        "analysis": {
            "usable_fbp": rep["usable_fbp"], "fb_gib": rep["fb_gib"],
            # What the target declares present and how many of those partitions the
            # hard rows do not support, plus the four FB disable words as the burn
            # will leave them: a burn order has to be checkable against the geometry
            # it claims, not just against the row list.
            "fb_declared_fbp": rep["fb_declared_fbp"],
            "fb_phantom_fbp": rep["fb_phantom_fbp"],
            "fb_words": fb_after,
            "sm_count": rep["sm_count"], "sm_per_gpc": rep["sm_per_gpc"],
            # Whole media/MIG block, same shape `report` prints: which engines
            # are live now and after this plan, what the OPT/STATUS readout
            # proved, and whether the software override route was even alive.
            "media": rep["media"],
            # Same reason `report` shows it: the SM numbers this plan moves are the
            # RECONFIG ones, and `sm_count` above cannot show that gap. Narrowed to
            # this plan's records when the plan carries the family (so the record
            # values in here are the ones in `burn`), the card's whole justified
            # readout when it carries none of them.
            "reconfig": analysis_reconfig,
            "nvlink_ok": rep["nvlink_ok"], "pcie_gen4_ok": rep["pcie_gen4_ok"],
            # The hard-row side of the same question: what the silicon allows
            # regardless of this plan, what the FF pool can still buy, and what
            # an RIR record would cost. A plan file is a burn order, and "these
            # rows buy 16 GiB" has to be checkable against the ceiling from it.
            "hard": rep["hard"],
        },
        "warnings": warnings,
        # A statement about what this burn order does NOT contain because the
        # snapshot could not be asked, so that a clean `sim` of a short plan cannot
        # be mistaken for a complete one (see the note above where it is filled).
        "incomplete": incomplete,
    }
