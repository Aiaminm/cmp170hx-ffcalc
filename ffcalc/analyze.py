from . import ffrecord, ffrows, hardrows, reconfig, rir
from .dump import int_value as _fuse_value
from .optionmap import (BY_KEY, ENGINES, FIELDS, FF_ROW_MAX, FF_ROW_MIN,
                        RECONFIG_KEYS, TOTAL_FBP, TOTAL_GPC, TPC_PER_GPC,
                        SM_PER_TPC, TOTAL_SYS_PIPE, BYTES_PER_FBP, popcount)

# Speed-select readout that the community register table labels the 1/32-rate
# slot. Our unlocked cards read 0x5 in these words because the feature-override
# island masks the fused slot; with the override off, the fused value is what
# runs, which is what burning chain2 blk78/79 changes (docs/BURNING.md section 8).
SS_THROTTLED = 0x5
# FEAT_READOUT_1 bit 6: the FP64 select's own throttle bit. FP64's select is a
# column fuse, so this bit is set on every card of ours no matter what the FF
# pool says, and FEAT_READOUT_1 only answers "is the compute rate throttled"
# once it is taken out (a card with the two rate records burnt reads 0x40).
FP64_THROTTLE_BIT = 0x40
# One override enable per throttled field: bit 3 of each 4-bit group of
# FEAT_OVR_SM_SPD_0 (the eight rate fields) and of FEAT_OVR_SM_SPD_1 (FP64).
# The value bits only count where the enable is set, so the pair of words
# answers "how many fields does the host override right now"; on a bare cold
# boot all nine reads 0 and the fused slot decides.
OVR_ENABLE_MASK = 0x88888888
OVR_FIELDS = 9
# NV_PTIMER GSP/firmware boot progress: every step done reads 0x3ff.
GFW_CLEAN = 0x3FF
# Reference clock the HBM PLL multiplies (NV_PFB_FBM_PLL_CFG1 coeff N, [15:8]).
PLL_REF_MHZ = 27
# The two HBM PLL coefficients seen on our cards: the loaded one (27 MHz x 64 =
# 1728 MHz, and the same value the host's own cmp_hbm_pm driver prints as
# busy_coeff) and the idle one (27 MHz x 20 = 540 MHz). Both cards read the idle
# coefficient with nothing on them and the loaded one under traffic, so the word
# is power management, not a stock/modified distinction.
HBM_BUSY_COEFF = 0x00014001
HBM_IDLE_COEFF = 0x00011401


def ff_rows_only(dump):
    return {r: v for r, v in dump["ff_rows"].items()
            if FF_ROW_MIN <= r <= FF_ROW_MAX}


def used_ff_rows(dump):
    return sorted(r for r, v in ff_rows_only(dump).items() if v != 0)


def free_ff_rows(dump):
    used = set(used_ff_rows(dump))
    return [r for r in range(FF_ROW_MIN, FF_ROW_MAX + 1) if r not in used]


def replay_blocks(dump):
    return ffrecord.replay(ff_rows_only(dump))


def decode_current(blocks_by_chain):
    from .optionmap import decode_field
    return {f.key: decode_field(blocks_by_chain, f) for f in FIELDS}


def _reconfig_target(field, overrides, rc, warnings):
    """The target for one RECONFIG byte, or None to skip the field.

    The value is whatever :mod:`ffcalc.reconfig` derived from this card's readout
    unless the caller passed one, and even then only if it stays inside what the
    readout attributes: an FF record can only clear bits, and clearing one that
    nothing attributes is how a copied record quietly costs a row for a bit that
    was never a RECONFIG disable.
    """
    if not rc["read"]:
        return None                                     # said once, below
    entry = rc["by_key"][field.key]
    target = overrides.get(field.key, entry["target"])
    over = (target | entry["ff"]) ^ entry["ff"]
    beyond = (entry["ff"] & ~target) & ~entry["clear"] & 0xff
    if over or beyond:
        warnings.append(
            "%s: the asked-for value 0x%02x is not what this card's readout "
            "supports (%s); it holds 0x%02x and %s, so the field is skipped"
            % (field.key, target,
               "; ".join(x for x in (
                   "0x%02x would have to be set from 0 and an FF record only "
                   "clears" % over if over else "",
                   "0x%02x is not a fused RECONFIG TPC disable on this card"
                   % beyond if beyond else "") if x),
               entry["ff"],
               "nothing of it is attributed" if not entry["clear"]
               else "0x%02x is" % entry["clear"]))
        return None
    if entry["reason"] and entry["noteworthy"]:
        # Said whether or not the field is planned: the refusals need a reason, and
        # a planned byte whose GPC is switched off needs the qualification that
        # comes with it (the SMs behind that GPC are insurance, not a gain).
        warnings.append(entry["reason"])
    if not entry["planned"]:
        return None
    return target


def resolve_targets(dump, overrides=None, mig_keys=(), reconfig_keys=(),
                    rc=None):
    """Target value per field, plus the warnings and the hard-floor violations.

    The default for every burnable field is its own ``*_DEFECTIVE``: the floor
    the silicon allows, which is also what makes the default plan's capacity
    number the real ceiling rather than an aspiration. A target that clears one
    of those bits is recorded in `violations` -- see :func:`hard_state` for what
    that state actually does to a card.

    `mig_keys` are the Chain-1 media-engine floorsweep fields the caller's plan
    carries, which is the difference between the default plan and ``--no-mig``.
    They default to 0 like any other burnable field, and they are held to the
    same proof as an explicit ``--set``: no ``STATUS_OPT_*`` readout, no row.

    `reconfig_keys` are the RECONFIG bytes the caller's plan carries: the default
    scope asks for the family (``--skip tpc_reconfig`` is how a plan opts out), and
    ``--set tpc_reconfig_gpc3=0x0`` asks for one byte with a chosen value. Their
    target is the one thing in here that is neither a constant nor a ``*_DEFECTIVE``
    floor: :mod:`ffcalc.reconfig` derives it from this card's three readouts, so a
    card whose readout does not close loses the field here with the reason as the
    warning rather than burning somebody else's byte. A ``--set`` value is checked
    against the same attribution instead of being trusted.
    """
    words = dump["option_words"]
    info = _info_words(dump)
    overrides = dict(overrides or {})
    for _key in mig_keys:
        overrides.setdefault(_key, 0)
    rc = reconfig.analyze(dump) if rc is None else rc
    reconfig_keys = set(reconfig_keys)
    targets = {}
    warnings = []
    violations = []
    # Asked-for RECONFIG bytes: the default scope asks for the family, `--set
    # tpc_reconfig_gpcN=` for one of them with a chosen value. Without the readout
    # the answer is one warning for the family, not eight for eight fields whose
    # target nobody can compute, so the whole family is dropped here.
    asked = set(key for key in RECONFIG_KEYS
                if key in reconfig_keys or key in overrides)
    if asked and not rc["read"]:
        warnings.append("%s: %s" % (reconfig.label(asked), rc["reason"]))
    for f in FIELDS:
        if not f.burnable:
            continue
        if f.key in RECONFIG_KEYS:
            if f.key in asked:
                target = _reconfig_target(f, overrides, rc, warnings)
                if target is not None:
                    targets[f.key] = target
            continue
        if f.opt_in and f.key not in overrides:
            continue
        if f.proof_keys:
            # Media-engine floorsweep (category "engine"): there is no
            # *_DEFECTIVE register for these, so the STATUS_OPT_* readout is
            # the only evidence that the engine exists on this die --
            # STATUS_OPT_* = OPT_DISABLE | OPT_DEFECTIVE, so the two words
            # having to agree is what says "no defects". If the snapshot did
            # not read them, the field is skipped rather than guessed at: an
            # FF row spent on an engine that turns out to be missing cannot be
            # given back. `--set` does not bypass this, because the value in a
            # `--set` says nothing about the silicon either.
            missing = [k for k in f.proof_keys if k not in info]
            if missing:
                warnings.append(
                    "%s: OPT_*/STATUS_OPT_* not in this snapshot (%s never "
                    "read), so this engine's defect state is unknown and no FF "
                    "row was planned for it -- re-capture the card (the "
                    "readout map grew) before asking for it"
                    % (f.key, "/".join(missing)))
                continue
            targets[f.key] = overrides.get(f.key, 0)
            continue
        if f.key in overrides:
            targets[f.key] = overrides[f.key]
        elif f.defect_key and f.defect_key in words:
            targets[f.key] = words[f.defect_key]
        elif f.key in words:
            targets[f.key] = words[f.key]
            if f.category != "pcie":
                warnings.append(
                    "%s: no %s in dump; assuming current value (no-op)"
                    % (f.key, f.defect_key))
        elif f.category == "pcie":
            targets[f.key] = 0
        else:
            warnings.append("%s: no value and no defect key; skipped" % f.key)
        if f.key in targets and f.defect_key and f.defect_key in words:
            defect = words[f.defect_key]
            if (targets[f.key] & defect) != defect:
                violations.append(f.key)
                warnings.append(
                    "%s: target 0x%x does not contain defective 0x%x, so %d of "
                    "those blocks are known bad. The shadow registers will still "
                    "read the target (STATUS_OPT_* follows OPT_DISABLE; the "
                    "defective mask does not force it back), and that is not "
                    "success: on this bench's 8 GB card, clearing a dead FBP's "
                    "disable bit left GSP-RM dead in the booter's instruction "
                    "fetch (PTOP_GFW_BOOT=0x1, gsp_riscv_status=0). Only an RIR "
                    "record overrules a hard row, and an 8 GB SKU card has no "
                    "free RIR slot to put one in"
                    % (f.key, targets[f.key], defect,
                       popcount(defect & ~targets[f.key])))
    return targets, warnings, violations


def _info_words(dump):
    """``dump["info"]`` with every value as an int.

    Info words arrive through two channels that write them differently -- the
    probe module through ``ingest`` writes ints, ``capture`` writes
    ``"0x..."`` strings -- so anything doing arithmetic on them has to
    normalise first, exactly like ``option_words``. Bad values are refused
    rather than guessed at.
    """
    return dict((k, _fuse_value(v, "info.%s" % k))
                for k, v in (dump.get("info") or {}).items())


def analyze_media(dump, targets, warnings, info=None):
    """What the media engines and MIG are now, and what the plan makes them.

    Per engine the caller gets two separate answers: ``planned`` (the gating
    fields are in this plan at all) and ``cleared`` (they are in it *at 0*, which
    is what actually switches the units on). ``after`` follows ``cleared``.

    There is no ``*_DEFECTIVE`` register for NVDEC/NVJPG/OFA, but the defect
    state is still readable: hardware computes ``STATUS_OPT_* = OPT_DISABLE |
    OPT_DEFECTIVE``, so the two words agreeing proves the engine exists on this
    die, and a STATUS bit outside OPT names a unit that no fuse can switch on.
    That comparison is the whole reason these three fields require the readout
    (``OptionField.proof_keys``) instead of trusting a ``--set``: a burnt row
    spent on silicon that is not there is the one mistake here that cannot be
    undone.
    """
    info = _info_words(dump) if info is None else info
    words = dump["option_words"]
    engines = []
    for label, opt_key, status_key, total, mask, gates in ENGINES:
        planned = all(k in targets for k in gates)
        # Being in the plan is not the same as being cleared: the media bits are
        # in the default plan at 0, but `--set nvdec_disable=0x1f` plans that
        # field at its factory value, and the honest number for that engine is
        # "still off". Reading `planned` as "cleared" is how a report ends up
        # promising five decoders a plan does not deliver.
        cleared = planned and not any(targets.get(k) for k in gates)
        e = {"label": label, "total": total, "keys": list(gates),
             "read": False, "planned": planned, "cleared": cleared,
             "now": None, "after": None, "defective": None}
        opt, status = info.get(opt_key), info.get(status_key)
        if opt is not None and status is not None:
            # Bits STATUS_OPT has that OPT_DISABLE does not = physical defects.
            defect = status & ~opt & mask
            e.update({"read": True, "opt": opt, "status": status,
                      "defective": defect,
                      "now": total - popcount(opt & mask),
                      "after": total - popcount(
                          (defect if cleared else opt) & mask)})
            if cleared and defect:
                warnings.append(
                    "%s: STATUS_OPT has 0x%x beyond OPT_DISABLE, so %d of the "
                    "%d units are physically missing -- clearing the fuse "
                    "unlocks the rest but cannot create those, and the FF rows "
                    "spent on them stay spent"
                    % (label, defect & mask, popcount(defect & mask), total))
        engines.append(e)

    # MIG is gated by SYS_PIPE, one pipe per GPC, and it is in the default plan
    # already; what the media-engine bits add on top (`--no-mig` leaves them) are
    # the engines the profiles report as DEC/JPEG/OFA. 1 pipe is what makes
    # `nvidia-smi mig -lgip` offer a single non-partitionable profile, which is
    # the "MIG works but only 1g" that the community kept running into.
    sp = words.get("sys_pipe_disable")
    sp_def = words.get("sys_pipe_defective", 0)
    sp_after = targets.get("sys_pipe_disable", sp)
    mig = {"read": sp is not None, "defective": sp_def,
           "now": (TOTAL_SYS_PIPE - popcount(sp | sp_def))
                  if sp is not None else None,
           "after": (TOTAL_SYS_PIPE - popcount(sp_after | sp_def))
                    if sp_after is not None else None}
    if mig["after"] == 1:
        why = ("sys_pipe_defective 0x%x leaves one" % sp_def if not sp_after
               else "sys_pipe_disable is that gate and this plan does not "
                    "clear it")
        warnings.append(
            "1 SYS_PIPE after this plan: MIG stays single-instance (`mig "
            "-lgip` shows one non-partitionable 1g profile); %s" % why)

    # Why an FF record is the only lever for these bits: the volatile route is
    # inert on datacenter GA100, so no write to CTRL_OPT_* moves STATUS_OPT_*.
    # (The 0x8238xx feature-override island is a different mechanism and is not
    # inert -- see runtime_state().)
    # Note the alias: 0x820084 is the word ffmacro reads as DSOV_STATUS and
    # demands be 0 inside the write window (and the floorsweep literature calls
    # it FUSE_DIS_SW_OVR, read as 1 under a running driver -- same register,
    # two names, two ends of the same fact). So the verdict rests on
    # EN_SW_OVERRIDE = 0, which says the override path is not enabled at all,
    # and DSOV is reported alongside so the reader can see both names.
    en, dsov = info.get("en_sw_override"), info.get("dsov_status")
    sw_override = {"read": en is not None and dsov is not None,
                   "en": en, "dsov": dsov,
                   "dead": en is not None and not en}
    # The other half of chain 1's unclaimed 1-bits, read out so the report can
    # say what is *not* being burned and why: DISPLAY (chain1 bits 78..82) and
    # DISP_HEAD stay fused on every GA100 because the part has no display
    # outputs, so those five bits are accounted for rather than "unknown".
    disp, heads = info.get("status_display"), info.get("status_disp_head")
    return {"mig": mig, "engines": engines, "sw_override": sw_override,
            "display": {"read": disp is not None and heads is not None,
                        "status": disp, "disp_head": heads}}


def hard_state(words, sku, violations):
    """The ceiling the hard rows impose, and what could still move it.

    Three different numbers get confused with each other, so they are computed
    separately here:

    ``ceiling_gib``   what the silicon allows: ``12 - popcount(*_DEFECTIVE)`` FBP,
                      times the per-FBP size of the SKU. ``*_DISABLE`` takes no
                      part in it -- the masks live in hard rows, which an FF
                      record cannot address at all (``ffcalc/hardrows.py``).
    ``ff_headroom_gib`` what the FF pool can still buy on this card right now:
                      the gap between today's ``fbp_disable`` and the floor. Zero
                      here means "this card's plan buys no memory", which is the
                      answer for a card whose ``disable`` equals its
                      ``defective``.
    ``records``       the RIR records that would lift the mask, one per dead FBP,
                      and ``rir`` says whether such a record could be placed at
                      all on this SKU.

    ``violations`` are the fields whose target clears a bit ``*_DEFECTIVE`` sets.
    The shadow registers do follow such a target (``STATUS_OPT_FBP`` tracks
    ``OPT_DISABLE``, defective does not force it back), so a readout agreeing is
    not success: on this bench's 8 GB card the un-disable was tried and GSP-RM
    died in the booter's instruction fetch (``PTOP_GFW_BOOT`` 0x1,
    ``gsp_riscv_status`` 0).
    """
    dead = hardrows.dead_fbps(words)
    per = BYTES_PER_FBP.get(sku)
    out = {"dead": dead, "ceiling_gib": None, "ceiling_fbp": None,
           "ff_headroom_gib": None, "beyond": sorted(violations),
           "located": hardrows.coord(hardrows.FBP_OFFSET, 12),
           "rir": rir.route(sku), "records": [], "read": dead["mask"] is not None}
    if not out["read"]:
        return out
    mask = dead["mask"]
    out["ceiling_fbp"] = TOTAL_FBP - popcount(mask)
    if per is not None:
        out["ceiling_gib"] = out["ceiling_fbp"] * per
    current = words.get("fbp_disable")
    if current is not None and per is not None:
        # What an FF record can hand back is exactly the set of partitions that
        # are switched off but not dead. Written as an intersection rather than a
        # subtraction: `disable` need not contain `defective` (a card left mid-
        # experiment by an un-disable has disable bits missing where defective
        # has them), and subtracting popcounts would go negative there.
        out["ff_headroom_gib"] = popcount((current & ~mask) & 0xfff) * per
    out["records"] = hardrows.rir_to_free(mask)
    return out


def _override_enabled(words):
    """How many of the nine speed-select fields the override pair covers.

    ``words`` is ``[FEAT_OVR_SM_SPD_0, FEAT_OVR_SM_SPD_1]``; None if either word
    is missing, since half a pair says nothing about coverage. Value bits are
    leftovers unless the field's own enable is set, so this counts enables only.
    """
    if any(w is None for w in words):
        return None
    return bin(words[0] & OVR_ENABLE_MASK).count("1") + bool(words[1] & 0x8)


def runtime_state(info):
    """What the card is running on *this boot*, as read from BAR0.

    The fuses decide the resource set: SM count, memory size, NVLink, link
    speed. They do not decide what rate the compute blocks run at, whether ECC
    is on, or what geometry the framebuffer is mapped with: those are the
    feature-override island and the FB block registers, written every boot by
    the driver-side unlocker and taken back by a power cut. Reading them keeps
    "the FF records allow it" from being mistaken for "this boot is running
    unthrottled with ECC on", which are claims about two different things.

    Values are the ones two unlocked CMP 170HX cards under a running driver
    read; a snapshot taken before this readout map existed reports the section
    as not read rather than guessing at it.
    """
    selects = dict((k, info[k]) for k in
                   ("ss_dp", "ss_ffma", "ss_fmla16", "ss_fmla32", "ss_imla0",
                    "ss_imla1", "ss_imla2", "ss_imla3", "ss_imla4")
                   if k in info)
    out = {}

    if selects or "feat_readout_1" in info or "feat_ovr_sm_spd_0" in info:
        readout = info.get("feat_readout_1")
        out["compute"] = {
            "read": "feat_readout_1" in info,
            "readout": readout,
            # The readout carries one bit per throttled field and bit6 is FP64's,
            # so the word as a whole says nothing about the compute rate: a card
            # with the two rate records burnt reads 0x40 and runs unthrottled.
            "rate_full_now": readout is not None
                             and (readout & ~FP64_THROTTLE_BIT) == 0,
            "fp64_throttled": None if readout is None
                              else bool(readout & FP64_THROTTLE_BIT),
            "override": [info.get("feat_ovr_sm_spd_0"),
                         info.get("feat_ovr_sm_spd_1")],
            "override_enabled": _override_enabled([info.get("feat_ovr_sm_spd_0"),
                                                   info.get("feat_ovr_sm_spd_1")]),
            "fused": selects,
            "fused_throttled": sorted(k for k, v in selects.items()
                                      if v == SS_THROTTLED),
        }

    ctrl, ecc_fused = info.get("ecc_ctrl"), info.get("opt_ecc_en")
    sram_keys = ("feat_ovr_ecc", "feat_ovr_ecc_1", "feat_ovr_ecc_2")
    if ctrl is not None or ecc_fused is not None:
        out["ecc"] = {
            "read": True,
            "fused": ecc_fused,
            "ctrl": ctrl,
            "dram_master": None if ctrl is None else bool(ctrl & 0x1),
            "dram_sideband": None if ctrl is None else bool(ctrl & 0x40),
            "sram": [info.get(k) for k in sram_keys],
            "sram_read": all(k in info for k in sram_keys),
        }

    geom = dict((k, info[k]) for k in ("fbpa_cfg1", "mmu_lmr",
                                       "cstatus_ramamount") if k in info)
    if geom:
        out["geometry"] = geom

    coeff = info.get("hbm_pll_coeff")
    hbm_state = None
    if coeff is not None:
        hbm_state = {HBM_BUSY_COEFF: "the busy coefficient the host unlocker "
                                      "programs",
                     HBM_IDLE_COEFF: "idle: HBM downclocked"}.get(
            coeff, "a coefficient the host unlocker does not use")
    out["board"] = {
        "lane_disable": info.get("opt_pcie_lane_disable"),
        "lane_defective": info.get("opt_pcie_lane_defective"),
        "gfw_boot": info.get("gfw_boot"),
        "gfw_clean": info.get("gfw_boot") == GFW_CLEAN,
        "hbm_pll_coeff": coeff,
        "hbm_mhz": None if coeff is None else PLL_REF_MHZ * ((coeff >> 8) & 0xff),
        "hbm_state": hbm_state,
    }

    iff = info.get("iff_record")
    debugctrl = info.get("fuse_debugctrl")
    macro = {
        "crc": info.get("crc_status"), "efp": info.get("efp_status"),
        "dsov": info.get("dsov_status"),
        "en_sw_override": info.get("en_sw_override"),
        "debugctrl": debugctrl,
        # bit1 (RWL) is the read multiplexer for the RIR macro: while it is set,
        # a row read is an RIR row and not a main-array row. Nothing here sets it
        # (that is a write, and RIR is not on our list), so it is reported only so
        # a snapshot taken by somebody who did set it is not read as the array.
        "rwl": None if debugctrl is None else bool(debugctrl & 0x2),
        "debugctrl_plm": info.get("fuse_debugctrl_plm"),
        "priv_mask": info.get("priv_mask"),
        "plm_fuse_wdata": info.get("plm_fuse_wdata"),
        "wdata_wr_secure": info.get("wdata_wr_secure"),
        "dis_program": info.get("dis_program"),
        "iff_window": None if iff is None else (iff & 0x1FF, (iff >> 16) & 0x1FF),
    }
    if any(v is not None for v in macro.values()):
        out["macro"] = macro
    return out


def _low_bit(mask):
    """Index of a mask's lowest set bit (0 for an empty mask)."""
    return (mask & -mask).bit_length() - 1 if mask else 0


def _high_bit(mask):
    """Index of a mask's highest set bit (0 for an empty mask)."""
    return mask.bit_length() - 1 if mask else 0


def analyze(dump, overrides=None, mig_keys=(), reconfig_keys=(), rc=None):
    blocks = replay_blocks(dump)
    rc = reconfig.analyze(dump, blocks) if rc is None else rc
    targets, warnings, violations = resolve_targets(dump, overrides, mig_keys,
                                                   reconfig_keys, rc)
    words = dump["option_words"]
    info = _info_words(dump)
    media = analyze_media(dump, targets, warnings, info)
    runtime = runtime_state(info)
    hard = hard_state(words, dump["sku"], violations)

    # A target can only be realised down to the defective floor: the mask is a
    # hard-row fact an FF record cannot overrule, so bits a target clears below it
    # stay dead and do not count as capacity. Flooring here (rather than trusting
    # the target) is what keeps `--set fbp_disable=0x0` from reporting 96 GiB on a
    # card whose silicon has 8 alive.
    fbp_floor = (hard["dead"]["mask"] or 0) if hard["read"] else 0
    fbp_cur = words.get("fbp_disable")
    fbp_tgt = targets.get("fbp_disable")
    usable_fbp = None
    fb_gib = None
    fb_now = None
    declared = phantom = None
    # The FF-pool side of the same geometry question: the four FB disable words are
    # four encodings of one decision, and a snapshot where they disagree describes a
    # framebuffer that cannot be walked (a partition switched on while its FB fabric
    # is still switched off). Report it whatever its origin; `gen` refuses to be the
    # burn that creates it.
    fb_words = hardrows.disable_consistency(words)
    if fb_words["consistent"] is False:
        warnings.append(
            "the four FB disable words do not mark one FBP set (%s): all three "
            "dies here carry one judgement in four words, so this card is either "
            "mid-experiment or the snapshot mixes sources; %d of the %d partitions "
            "are not marked the same way twice, and a partition whose FB fabric "
            "disagrees with it has no walkable geometry behind it"
            % (hardrows.fmt_fbp_sets(fb_words["sets"]),
               popcount(fb_words["disagrees"]), TOTAL_FBP))
    if fbp_cur is not None:
        fb_now = (TOTAL_FBP - popcount(fbp_cur & 0xfff)) * \
            BYTES_PER_FBP[dump["sku"]]
    if fbp_tgt is not None:
        usable_fbp = TOTAL_FBP - popcount((fbp_tgt | fbp_floor) & 0xfff)
        fb_gib = usable_fbp * BYTES_PER_FBP[dump["sku"]]
        # The predicate a capacity number either satisfies or does not, stated as
        # arithmetic: what the target *declares* present -- its own mask, nothing
        # floored, because the shadow registers really do follow it -- against what
        # ``*_DEFECTIVE`` says is there. Every declared partition past the floor is
        # a read the boot geometry walk issues into silicon that is not there.
        declared = TOTAL_FBP - popcount(fbp_tgt & 0xfff)
        if hard["read"]:
            phantom = max(0, declared - hard["ceiling_fbp"])
        if dump["sku"] == "8gb" and usable_fbp > 10:
            warnings.append(
                "%d FBP usable -> %d GiB; production A100 caps at 10 FBP/80 "
                "GiB, verify geometry encoding before trusting >80" %
                (usable_fbp, fb_gib))
        if fbp_floor & ~fbp_tgt:
            warnings.append(
                "fbp_disable target 0x%x clears %d FBP that fbp_defective marks "
                "dead: the target declares %d partitions, this die has %d live, so "
                "%d are phantom. The potential stays at the hard ceiling (%d GiB, "
                "%d FBP), not the %d GiB the raw target implies, and the shadow "
                "words reading the target is not success: the boot geometry walk "
                "reads the partitions the words claim, and on this bench's 8 GB "
                "card it stopped at PTOP_GFW_BOOT=0x1 with gsp_riscv_status=0"
                % (fbp_tgt, popcount(fbp_floor & ~fbp_tgt), declared,
                   hard["ceiling_fbp"], phantom, fb_gib, usable_fbp,
                   declared * BYTES_PER_FBP[dump["sku"]]))

    # Same flooring on the compute side: a GPC or TPC the factory marked dead does
    # not come back because a disable bit was cleared.
    gpc_tgt = targets.get("gpc_disable", 0)
    gpc_def = words.get("gpc_defective", 0) or 0
    gpc_now = ((words.get("gpc_disable") or 0) | gpc_def) & 0xff
    tpc_tgts = [targets.get("tpc_gpc%d_disable" % i, 0) for i in range(TOTAL_GPC)]
    tpc_defs = [words.get("tpc_gpc%d_defective" % i, 0) or 0
                for i in range(TOTAL_GPC)]
    sm_count = None
    per_gpc = []
    if "gpc_disable" in targets:
        sm_count = 0
        for i in range(TOTAL_GPC):
            if ((gpc_tgt | gpc_def) >> i) & 1:
                per_gpc.append(0)
                continue
            t = TPC_PER_GPC - popcount((tpc_tgts[i] | tpc_defs[i]) & 0xff)
            per_gpc.append(t * SM_PER_TPC)
            sm_count += t * SM_PER_TPC

    # What the readout says that no FF record can act on, said once per snapshot
    # rather than per GPC: content in the RECONFIG window that belongs to no GPC,
    # SMs the TPC status words withhold without any fuse term behind them, and
    # RECONFIG bits the register reports that this card's FF pool does not own.
    if rc["read"]:
        counts = rc["counts"]
        if rc["unassigned"]:
            warnings.append(
                "%s in the RECONFIG window (chain1 blk24..28) and no GPC's byte "
                "position explains it: the positions of GPC0/1/2/6 are "
                "extrapolated from the four that read out on a real die, so this "
                "may be a RECONFIG byte of a GPC this layout does not describe -- "
                "a record rewrites the whole block, so ffcalc keeps those bytes "
                "as they are"
                % ", ".join("chain1 blk%d[%d:%d] holds 0x%04x"
                            % (b["block"], _low_bit(b["mask"]),
                               _high_bit(b["mask"]), b["value"])
                            for b in rc["unassigned"]))
        if counts["tpcs_rcfg_only"]:
            warnings.append(
                "%d RECONFIG bit(s) that OPT_TPC_RECONFIG (0x820788+4*gpc) reports "
                "while this card's FF pool holds no bit there: that disable does "
                "not come from the FF pool, so no record of ours reaches it and "
                "none was planned (burning the block would cost a row and change "
                "nothing)" % counts["tpcs_rcfg_only"])
        if counts["tpcs_latch"]:
            warnings.append(
                "%d SM(s) of this card's TPC status come from the per-GPC word at "
                "0x820838+4*gpc, which is neither DISABLE, DEFECTIVE nor "
                "RECONFIG&~OVR: it is a runtime term with no FF lever behind it, so "
                "those SMs stay out of reach of any plan here -- and after an "
                "identity change they are the first suspects when SM_OPT is still "
                "short" % (counts["tpcs_latch"] * SM_PER_TPC))
        if counts["tpcs_unknown"]:
            warnings.append(
                "%d TPC(s) the status words disable that none of the four terms "
                "explains (0x820c38+4*gpc minus DISABLE, DEFECTIVE, RECONFIG&~OVR "
                "and 0x820838+4*gpc): the equation does not close on this card, so "
                "no RECONFIG clear is promised here"
                % counts["tpcs_unknown"])

    nvlink = targets.get("nvlink_disable")
    pcie_clear = all(targets.get(k) == 0 for k in (
        "disable_gen3_speed_bit1", "disable_gen3_speed_bit9",
        "pcie_magic_gen4_dis", "pcie_boot_gen23_dis", "pcie_boot_gen3_dis"))

    # The fourth term of the TPC status equation, as this snapshot reads it. The
    # two SM numbers of the section are the point of it: ``sm_count`` above is
    # what the DISABLE/DEFECTIVE words allow, which on a card whose RECONFIG bytes
    # bite is not what it runs with -- and after an identity change it is what it
    # will *not* run with until those bytes are cleared (docs/BURNING.md 14).
    gpc_after = ((targets.get("gpc_disable", words.get("gpc_disable") or 0))
                 | gpc_def) & 0xff
    reconfig_section = reconfig.section(rc, gpc_now, gpc_after)
    # Which of the bytes this snapshot justifies the caller's plan actually
    # carries: `report` shows the whole readout, and a record line that no plan of
    # this card's would burn has to read as a possibility, not as a promise.
    reconfig_section["asked"] = sorted(key for key in reconfig_section["keys"]
                                       if key in targets)

    return {
        "sku": dump["sku"],
        "uuid": dump.get("uuid"),
        "fingerprint": dump.get("fingerprint"),
        "ff_rows_state": ffrows.coverage(dump)[0],
        "ff_rows_used": len(used_ff_rows(dump)),
        "ff_rows_free": len(free_ff_rows(dump)),
        "current": decode_current(blocks),
        "words": words,
        "targets": targets,
        "usable_fbp": usable_fbp,
        "fb_gib": fb_gib,
        "fb_now_gib": fb_now,
        # What the target declares present, how many of those partitions the hard
        # rows do not support, and whether the four FB disable words even describe
        # one geometry: three numbers a capacity claim has to be checked against.
        "fb_declared_fbp": declared,
        "fb_phantom_fbp": phantom,
        "fb_words": fb_words,
        "sm_count": sm_count,
        "sm_per_gpc": per_gpc,
        # The RECONFIG term: what the four TPC-status terms say per GPC, the two
        # SM numbers they imply (today's and with the planned clears burnt), and
        # the per-block record values this card's own readout produced. The
        # `sm_count` above cannot show this gap, because it is computed from
        # DISABLE/DEFECTIVE alone.
        "reconfig": reconfig_section,
        "nvlink_ok": (nvlink == 0) if nvlink is not None else None,
        "pcie_gen4_ok": pcie_clear,
        "media": media,
        "runtime": runtime,
        "hard": hard,
        "warnings": warnings,
    }
