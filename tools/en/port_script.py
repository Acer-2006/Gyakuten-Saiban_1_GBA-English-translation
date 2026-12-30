#!/usr/bin/env python3
"""
Port the English DS (Phoenix Wright: Ace Attorney) script into a GBA
Gyakuten Saiban script file, section by section.

For each GBA section we find the matching DS section, then walk the DS
token stream: English text and DS-compatible inline commands come from
the DS side; every command that has a GBA counterpart is emitted with
the GBA arguments (so backgrounds, animations, evidence, flags and flow
use GBA ids). GBA-only commands are kept in order. Jump offsets (cmd 35
and header jump descriptors) are remapped to the new token positions.

usage: port_script.py GBA.phscr DS.bin OUT.phscr [report.txt]
"""
import sys, collections, struct, json, difflib, os, glob
sys.path.insert(0, os.path.dirname(__file__))
from phscr import GBA_ARGS, load, section_bounds, tokens, parse

DS_ARGS = {int(k, 16): v for k, v in json.load(open(os.path.join(os.path.dirname(__file__), 'ds_args.json'))).items()}
DS_ONLY = {0x69, 0x6b, 0x74, 0x5d, 0x75, 0x4d, 0x4e, 0x65, 0x6f, 0x78}
GAMEOVER_CHECK = 0x5F   # GBA: the DS's 7A (script_commands3.c)
# Commands whose DS arguments can be used directly on GBA when unmatched
DS_KEEP = {0x01, 0x02, 0x03, 0x07, 0x0B, 0x0C, 0x0D, 0x0E, 0x11, 0x14, 0x16, 0x1F,
           0x21, 0x24, 0x27, 0x2B, 0x2D, 0x2E, 0x30, 0x40, 0x41, 0x49, 0x4C}
TEXT_CMDS = {0x01, 0x02, 0x03, 0x07, 0x0B, 0x0C, 0x2D, 0x30}  # never matched from GBA: DS owns text flow
KEYED_OPS = {0x05, 0x0E, 0x1B, 0x1E, 0x26, 0x39, 0x43}  # align on (op, first arg): music, speaker, background, person,
                                            # input lock on / off, map marker (which one, shown or put away),
                                            # penalty bar shown / hidden
DS_ARGS_WIN = {0x0E}
# Commands taken from the DS as they are, at the DS's places, with the GBA's own
# ones left out: the text box being shown / hidden (1C), screen shakes (27),
# sound effects (06) and white flashes (12 with blend mode 3). The text is the
# DS's, so these follow its flow; taking them from the GBA put text in a hidden
# text box and doubled shakes and sounds where the two scripts differ.
#
# The evidence plate (13 show, 14 hide) is the DS's too: the DS shows some
# evidence the GBA doesn't (the pistol while Gumshoe talks about it) and keeps
# a plate up longer or shorter to fit its own lines. The DS also hides the
# plate with 69 62 243.
# Name tags (0E) are the DS's as well: the lines are, and a name tag left in
# from a Japanese line the DS doesn't have put the wrong name on the next line
# (66 lines, e.g. Maya's "Nick, what does that mean for our case?" under Phoenix).
# Music cues are the DS's as well (05 play / fade in, 22 fade out / stop, 23
# pause / resume, 47 volume): the DS starts and fades its music on other lines
# than the Japanese script in about 96 places, fades out more slowly in many
# (120 frames where the GBA took 60), lowers the music under a few lines and
# plays another song in a few scenes. The two games number their songs alike
# and the commands work alike.
DS_MUSIC = {0x05, 0x22, 0x23, 0x47}
# The person fading out (31 4) and in (31 3) when the person shown changes
# (Will Powers and Maya at the detention center) is the DS's too: both games
# fade out, wait, fade in, and the waits are the DS's (text flow). Taken from
# the GBA, its fades were put among the DS's waits: the fade-in started on the
# same frame as the fade-out (Maya half see-through and low), or was left out
# (Will gone for ten lines). Both orders the DS uses (fade-in before or after
# the 1E) work alike on the GBA: a new person keeps the slot's fade.
# (Fades of a numbered animation, 31 xx04, stay the GBA's: the two games
# number that animation differently.)
# Fades to white (12 with blend mode 4) are the DS's too, like the flashes that
# end them: paired with the GBA's by kind, one was put a page late (April
# May changed without the screen going white first, and it went white
# before "She did it!" instead; the first "Pink Princess" lost its fade and
# the second had two).
# Penalties (2B) are the DS's as well: when Phoenix shows the wrong evidence
# on purpose ("Oh. Whoops. Wrong evidence.", Turnabout Goodbyes, day 2) the
# DS's penalty after his line and the Japanese one at the end of the scene
# were both kept, and the mistake cost two marks.
DS_AUTH = {0x06, 0x1C, 0x27, 0x13, 0x14, 0x0E, 0x2B} | DS_MUSIC
def ds_auth(op, args):
    return op in DS_AUTH or (op == 0x12 and args and args[0] >> 8 in (3, 4)) \
        or (op == 0x31 and args and not args[0] >> 8)
DS_PLATE_HIDE = (0x62, 0x243)
PLATE_OPEN_WAIT, PLATE_CLOSE_WAIT = 15, 24   # frames the DS waits on 13 / 14 (measured)
SCEN_IDX = None
def evidence_id(v):
    """DS evidence number -> GBA (from the third episode on the DS numbers one item differently)"""
    if SCEN_IDX is not None and SCEN_IDX >= 5 and v & 0xFF == 0x25:
        return (v & ~0xFF) | 0x34
    return v
# sound effects the DS added (SE04F, SE050: sounds from the GBA sequels) are
# added to the GBA song table after its last entry (tools/en/port_sfx.py)
SE_MAP = {121: 111, 122: 112}
CENTRE = 0x5D      # DS: centre the following lines (1) / stop (0); en_text in vwf.c
DS_WAIT = 0x4E     # DS: hold for n frames -> GBA wait (0C)
# Hold it! (1), Objection! (2 left, 3 right, 11 centre), Take that! (4), Hold it! centre (10)
SPEECH_BUBBLES = {1, 2, 3, 4, 10, 11}
def ds_text_speed(v):
    """0B: at DS text speed n a letter comes every ceil(n/2) frames (default and
    0xFF: every 2), at GBA speed n every n frames (measured in both games)"""
    return v if v in (0, 0xFF) else (v + 1) // 2
ANIM_MAP = {}   # 'scenario_x:person:dsval' -> gba value (learn_anim_map.py)
CHAPTER_POSES, CHAPTER_USUAL = {}, {}
# What each DS animation shows (anim_looks.json): every DS person animation was
# recorded frame by frame and matched to the GBA animation it was made from
# (the same pictures changing on the same frames). GBA animations with the
# same timing and the same picture are one "look" drawn for different places
# (cut off lower down for the witness stand, behind the glass...).
LOOK_DS, LOOK_CLS, LOOK_MEMBERS = {}, {}, {}

def load_looks():
    global LOOK_DS, LOOK_CLS, LOOK_MEMBERS
    if LOOK_DS:
        return
    lp = os.path.join(os.path.dirname(__file__), 'anim_looks.json')
    if not os.path.exists(lp):
        return
    d = json.load(open(lp))
    LOOK_DS = {tuple(int(x, 16) for x in k.split(':')): v for k, v in d['ds'].items()}
    LOOK_CLS = {tuple(int(x, 16) for x in k.split(':')): v for k, v in d['cls'].items()}
    m = collections.defaultdict(list)
    for (p, g), c in LOOK_CLS.items():
        m[(p, c)].append(g)
    LOOK_MEMBERS = {k: sorted(v) for k, v in m.items()}

def ds_look(person, v):
    """the GBA animations showing what DS animation v shows (None: unknown)"""
    g = LOOK_DS.get((person & 0xFF, v))
    if g is None:
        return None
    c = LOOK_CLS.get((person & 0xFF, g))
    return LOOK_MEMBERS.get((person & 0xFF, c), [g]) if c is not None else [g]

def same_look(person, a, b):
    if a == b:
        return True
    ca, cb = LOOK_CLS.get((person & 0xFF, a)), LOOK_CLS.get((person & 0xFF, b))
    return ca is not None and ca == cb
ANIM_TAG = ''  # matched for alignment, but the DS arguments are used (speaker nametag)
JUMP_IN_SECTION = 0x35
GBA_BG_COUNT = 0x70  # entries in gBackgroundTable


def sig(toks):
    return (any(t >= 0x80 for t in toks), tuple(toks[:3]))


# ---------------------------------------------------------------- section pairing
# Sections are paired by a global, order-preserving alignment (the DS inserted
# and split some sections). The similarity of two sections uses only things
# that don't depend on the language: the command sequence, and the speaker /
# music / background / sound / jump sequence.
SIG_OPS = (0x0E, 0x05, 0x1B, 0x06, 0x35, 0x36, 0x08, 0x09, 0x0A, 0x0F, 0x10, 0x19, 0x1A, 0x40, 0x41, 0x1E, 0x07)
def feats(b, x, ds):
    ops, sig = [], []
    for pos, kind, op, a in parse(tokens(b, *x), DS_ARGS if ds else GBA_ARGS)[0]:
        if kind != 'cmd': continue
        if ds and op in DS_ONLY: continue
        ops.append(op)
        if op in SIG_OPS:
            if op == 0x06 and ds: a = [((a[0] & 0xFF) << 8) | (a[1] & 0xFF)] if len(a) > 1 else a
            if op == 0x1E: a = a[:1]
            sig.append((op,) + tuple(a[:1]))
    return ops, sig
def score(fg, fd):
    r1 = difflib.SequenceMatcher(None, fg[0], fd[0], autojunk=False).ratio()
    if not fg[1] and not fd[1]: r2 = r1
    else: r2 = difflib.SequenceMatcher(None, fg[1], fd[1], autojunk=False).ratio()
    return 0.5 * r1 + 0.5 * r2
def align(gb, G, db, D, band=30, thresh=0.45):
    gi_list = [i for i, x in enumerate(G) if x]
    dj_list = [j for j, x in enumerate(D) if x]
    FG = {i: feats(gb, G[i], False) for i in gi_list}
    FD = {j: feats(db, D[j], True) for j in dj_list}
    n, m = len(gi_list), len(dj_list)
    NEG = -1e9
    dp = [[NEG] * (m + 1) for _ in range(n + 1)]
    bt = [[None] * (m + 1) for _ in range(n + 1)]
    for a in range(n + 1): dp[a][0] = 0
    for c in range(m + 1): dp[0][c] = 0
    cache = {}
    for a in range(1, n + 1):
        gi = gi_list[a - 1]
        for c in range(1, m + 1):
            dj = dj_list[c - 1]
            best, arg = dp[a - 1][c], 'up'
            if dp[a][c - 1] > best: best, arg = dp[a][c - 1], 'left'
            if abs(dj - gi) <= band:
                s = score(FG[gi], FD[dj]); cache[(gi, dj)] = s
                v = dp[a - 1][c - 1] + (s - thresh)
                if s >= thresh and v > best: best, arg = v, 'diag'
            dp[a][c] = best; bt[a][c] = arg
    pairs = {}
    a, c = n, m
    while a > 0 and c > 0:
        arg = bt[a][c]
        if arg == 'diag':
            pairs[gi_list[a - 1]] = (dj_list[c - 1], cache[(gi_list[a - 1], dj_list[c - 1])]); a -= 1; c -= 1
        elif arg == 'up': a -= 1
        else: c -= 1
    return pairs


def pair_sections(gb, G, db, D):
    """Return dict gba_section_index -> ds_section_index."""
    pairs = {gi: dj for gi, (dj, sc) in align(gb, G, db, D).items()}
    fill_gaps(gb, G, db, D, pairs)
    pair_statements(gb, G, db, D, pairs)
    return pairs


def pair_statements(gb, G, db, D, pairs):
    """A cross-examination statement goes with the DS statement whose Hold it!
    conversation (0F) is the one its own Hold it! conversation is paired with.
    The statements of a testimony are short sections that all look alike, and
    the alignment can pair them one place off: in Cody Hackins's testimony
    (Turnabout Samurai, day 2) the DS's first section is one place further on
    than the Japanese one, the first statement was paired right and the other
    eight with the DS statement before their own, so the cross-examination
    showed "I wanted to see a Steel Samurai rehearsal, just once." twice, and
    each statement after it one place late (the last one never came)."""
    def holdit(b, x, args):
        for pos, kind, op, a in parse(tokens(b, *x), args)[0]:
            if kind == 'cmd' and op == 0x0F and a:
                return a[0]
        return None
    ds_by_holdit = {}
    for dj, x in enumerate(D):
        if x:
            h = holdit(db, x, DS_ARGS)
            if h is not None:
                ds_by_holdit.setdefault(h, []).append(dj)
    for gi, x in enumerate(G):
        if not x:
            continue
        h = holdit(gb, x, GBA_ARGS)
        if h is None or h < 0x80 or (h - 0x80) not in pairs or pairs[h - 0x80] is None:
            continue
        cands = ds_by_holdit.get(pairs[h - 0x80] + 0x80, [])
        if len(cands) == 1 and pairs.get(gi) != cands[0]:
            pairs[gi] = cands[0]


def _ops_ratio(gb, g, db, d):
    gops = [x[2] for x in parse(tokens(gb, *g), GBA_ARGS)[0] if x[1] == 'cmd']
    dops = [x[2] for x in parse(tokens(db, *d), DS_ARGS)[0] if x[1] == 'cmd' and x[2] not in DS_ONLY]
    return difflib.SequenceMatcher(None, gops, dops, autojunk=False).ratio()


def fill_gaps(gb, G, db, D, pairs):
    """Sections the DS rewrote (longer TV show intro, merged lines...) don't
    align by signature. Pair a leftover GBA section with the unpaired DS
    section that sits between its neighbours' partners, or failing that with
    a very similar DS section close by (a DS section may serve two GBA ones)."""
    for gi in range(len(G)):
        if gi in pairs or not G[gi]:
            continue
        lo = max([pairs[k] for k in pairs if k < gi] or [-1])
        hi = min([pairs[k] for k in pairs if k > gi] or [len(D)])
        used = set(pairs.values())
        free = [dj for dj in range(lo + 1, hi) if D[dj] and dj not in used]
        best = max(((_ops_ratio(gb, G[gi], db, D[dj]), dj) for dj in free), default=(0, None))
        # a single leftover DS section between the neighbours' partners is the
        # counterpart even when the DS reworked it heavily
        if best[1] is not None and (best[0] >= 0.3 or (len(free) == 1 and best[0] >= 0.1)):
            pairs[gi] = best[1]
            continue
        near = [dj for dj in range(max(0, lo - 2), min(len(D), hi + 3)) if D[dj]]
        best = max(((_ops_ratio(gb, G[gi], db, D[dj]), dj) for dj in near), default=(0, None))
        if best[1] is not None and best[0] >= 0.75:
            pairs[gi] = best[1]


# What the Japanese GBA scripts do with each person's animations (script
# command 1E person, talking, idle): the text engine plays "talking" while a
# page is typed and "idle" once it waits, whoever is speaking, so the GBA
# gives a talking animation its own idle partner, and shows a person who is
# not speaking with an idle pose in both places. A DS pose mapped value by
# value can break that (a talking animation as the idle one: the mouth goes
# on moving after the line ends, or while someone else talks).
JP_PAIRS = None

def jp_pairs():
    global JP_PAIRS
    if JP_PAIRS is None:
        d = os.path.join(os.path.dirname(__file__), '..', '..', 'script')
        pairs = collections.defaultdict(collections.Counter)
        for f in sorted(os.listdir(d)):
            if f.startswith('scenario_') and f.endswith('.phscr'):
                b, n, offs = load(os.path.join(d, f))
                for x in section_bounds(b, offs):
                    if x:
                        for pos, kind, op, a in parse(tokens(b, *x), GBA_ARGS)[0]:
                            if kind == 'cmd' and op == 0x1E and a and a[0]:
                                pairs[a[0]][(a[1], a[2])] += 1
        partner, talker = {}, {}
        for person, c in pairs.items():
            pc, tc = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
            for (t, i), k in c.items():
                if t != i:
                    pc[t][i] += k
                    tc[i][t] += k
            partner[person] = {t: v.most_common(1)[0][0] for t, v in pc.items()}
            talker[person] = {i: v.most_common(1)[0][0] for i, v in tc.items()}
        JP_PAIRS = (pairs, partner, talker)
    return JP_PAIRS

def fix_pose_pair(person, t, i, ds_silent):
    """(talking, idle) as the GBA would have it. ds_silent: the DS gives the
    person the same pose twice (they are not the one speaking)."""
    pairs, partner, talker = jp_pairs()
    if (t, i) in pairs.get(person, ()):
        return t, i
    pt, tk = partner.get(person, {}), talker.get(person, {})
    if ds_silent:
        v = pt.get(t, t)            # a talking animation -> its idle pose
        return v, v
    if t not in pt and t in tk:     # an idle pose given as the talking one
        t = tk[t]
    if t in pt:
        return t, pt[t]
    return t, (t if i in pt else i)

def cmd_bgs(cmds, ds=False):
    """token pos -> background in force, along a command list"""
    res, bg = {}, None
    for x in cmds:
        if x[2] == 0x1B and x[3]:
            bg = 0xFF if (ds and x[3][0] == 0xFFF) else x[3][0] & 0x7FFF
        res[x[0]] = bg
    return res

def align_poses(gcmds, dcmds):
    """DS token pos -> GBA pose arguments, for the DS poses that line up"""
    g1 = [x for x in gcmds if x[2] == 0x1E and x[3]]
    d1 = [x for x in dcmds if x[2] == 0x1E and x[3]]
    gbg, dbg = cmd_bgs(gcmds), cmd_bgs(dcmds, True)
    res = {}
    if [x[3][0] for x in g1] == [x[3][0] for x in d1]:
        for a, b in zip(g1, d1):
            res[b[0]] = a[3]
        return res
    def ok(a, b):
        person, dv, gv = b[3][0], b[3][1], a[3][1]
        if a[3][0] != person:
            return False
        # the same place: a GBA pose for another background is drawn elsewhere
        if gbg.get(a[0]) is not None and dbg.get(b[0]) is not None and gbg[a[0]] != dbg[b[0]]:
            return False
        known = ANIM_VOTES.get((person, dv))
        return person == 0 or not known or gv in known
    # longest run of compatible pairs, in order (dynamic programming)
    n, m = len(g1), len(d1)
    L = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            L[i][j] = max(L[i + 1][j], L[i][j + 1], L[i + 1][j + 1] + 1 if ok(g1[i], d1[j]) else 0)
    i = j = 0
    while i < n and j < m:
        if ok(g1[i], d1[j]) and L[i][j] == L[i + 1][j + 1] + 1:
            res[d1[j][0]] = g1[i][3]
            i += 1
            j += 1
        elif L[i + 1][j] >= L[i][j + 1]:
            i += 1
        else:
            j += 1
    return res

ANIM_VOTES = {}
POSES_BG = {}     # (background, person) -> poses the Japanese game shows there
# Poses drawn behind the visitor's room glass (Maya held in Turnabout Sisters),
# learnt from the DS's own "in front of the glass" marks (learn_glass.py)
VISITORS_ROOM = 0x1E
GLASS = {}
# How far down the screen each GBA animation is drawn (pose_bottoms.json,
# learn_pose_bottoms.py): (person, animation) -> bottom row. The Japanese game
# draws people at the witness stand, the benches and the judge's desk with
# animations that end at the top of the desk; the same expression drawn for
# another place goes down to the bottom of the screen and covers the desk.
BOTTOMS = {}
FRONT_SLACK = 4         # rows an animation may end lower than the place's own


def glass_front(gtoks, dtoks):
    """People in front of the visitor's room glass in this section: the DS puts
    them there (4D 1E 0 after their 1E), or the Japanese section shows them
    there only in poses drawn in front of it. A pose for them is never one
    drawn behind the glass: Maya's "But he definitely did it." had her
    Turnabout Sisters pose, sitting at the counter on Will Powers' side."""
    front, who = set(), None
    for pos, kind, op, a in parse(dtoks, DS_ARGS)[0]:
        if kind == 'cmd' and op == 0x1E and a:
            who = a[0] & 0xFF
        elif kind == 'cmd' and op == 0x4D and len(a) >= 2 and a[0] == VISITORS_ROOM and a[1] == 0 and who:
            front.add(who)
    shown, bg = collections.defaultdict(set), None
    for pos, kind, op, a in parse(gtoks, GBA_ARGS)[0]:
        if kind == 'cmd' and op == 0x1B and a:
            bg = a[0] & 0x7FFF
        elif kind == 'cmd' and op == 0x1E and a and a[0] and bg == VISITORS_ROOM:
            shown[a[0] & 0xFF].update(a[1:3])
    for person, poses in shown.items():
        if person in GLASS:
            if poses & GLASS[person]:
                front.discard(person)
            else:
                front.add(person)
    return front

def merge_section(gtoks, dtoks, choice_ids=None):
    """Return (out_tokens, gpos_to_out, patches, stats, dpos_to_out, rec_pairs).

    Jumps: the text is the DS's, so a jump lands where the DS script's own
    jump lands. dpos_to_out maps each DS token position to where it ends up
    in out; patches carry the DS's in-section target where the DS has the
    same jump, and rec_pairs pairs the GBA's jump records (header entries
    used by 35 / 36) with the DS's."""
    g, _ = parse(gtoks, GBA_ARGS)
    d, _ = parse(dtoks, DS_ARGS)
    gcmds = [x for x in g if x[1] == 'cmd' and x[2] not in TEXT_CMDS]
    dcmds = [x for x in d if x[1] == 'cmd' and x[2] not in DS_ONLY and x[2] not in TEXT_CMDS]
    def key(x):
        op, args = x[2], x[3]
        if op == 0x1B and args and args[0] == 0xFFF:   # DS "no background" is the GBA's FF
            return (op, 0xFF)
        if op in KEYED_OPS and args:
            return (op, args[0])
        if op == 0x12 and args:     # screen blends pair by kind: fades only with fades, flashes with flashes
            return (op, args[0] >> 8)
        return (op,)
    sm = difflib.SequenceMatcher(None, [key(x) for x in gcmds], [key(x) for x in dcmds], autojunk=False)
    d2g = {}
    for bl in sm.get_matching_blocks():
        for k in range(bl.size):
            d2g[dcmds[bl.b + k][0]] = bl.a + k  # ds token pos -> gcmd index
    gmatched = set(d2g.values())
    out = []
    gpos_to_out = {}
    patches = []  # (out_index_of_arg, gba_target_token_pos, ds_target_token_pos or None)
    dpos_to_out = {}
    rec_pairs = {}
    emitted = set()
    stats = {'dropped_ds': 0, 'inserted_gba': 0, 'unmatched_kept': 0}
    plate = [None]    # evidence plate shown (None: as the section before left it)

    # Point-at results. The DS points on its touch screen and starts each
    # result with 39 1F00 (its point-at screen put away) and the speaker at
    # the bench. Here the pointer is on the top screen, so it goes there (40,
    # else it stayed over Phoenix and the judge until the DS's own 40 lines
    # later), and the Japanese script's redrawing of the plan with its
    # markers for the first line (the DS shows no plan there) goes: it left
    # the killer and victim markers over the judge.
    ds_point_clear = any(k == 'cmd' and op == 0x39 and a and a[0] == 0x1F00 for p_, k, op, a in d)
    ds_markers = set(a[0] >> 8 for p_, k, op, a in d if k == 'cmd' and op == 0x39 and a and a[0] & 1)
    ds_bgs = set(a[0] & 0x7FFF for p_, k, op, a in d if k == 'cmd' and op == 0x1B and a)

    def plan_redraw(js):
        """GBA-only commands of a point-at result that redraw what the DS shows on its touch screen"""
        if not ds_point_clear:
            return set()
        res = set()
        for k, j in enumerate(js):
            op, a = gcmds[j][2], gcmds[j][3]
            if op in (0x39, 0x3A, 0x3B, 0x3C, 0x3D) and a and (a[0] >> 8) not in ds_markers and \
                    (op != 0x39 or a[0] & 1):
                res.add(k)
            elif op == 0x1B and a and (a[0] & 0x7FFF) not in ds_bgs:
                res.add(k)
                if k > 0 and gcmds[js[k - 1]][2] == 0x1E and tuple(gcmds[js[k - 1]][3][:1]) == (0,):
                    res.add(k - 1)
        return res

    ds_health_bar = any(k == 'cmd' and op == 0x43 for p_, k, op, a in d)

    def gba_only_ok(j):
        """GBA-only commands are kept, except poses (the DS decides who is
        shown); a GBA "nobody" right before a GBA background change stays, so
        a picture the DS moved to its touch screen (a map) is not drawn over.
        Where the DS shows and hides the penalty bar itself, the GBA's own
        commands for it go (the bar came back a line before the DS's)."""
        if gcmds[j][2] == 0x43 and ds_health_bar:
            return False
        if gcmds[j][2] != 0x1E:
            return True
        return tuple(gcmds[j][3][:1]) == (0,) and j + 1 < len(gcmds) and gcmds[j + 1][2] == 0x1B

    def emit_ds(op, args):
        if op == 0x13:
            # the DS holds the script while the evidence picture opens (15
            # frames) and closes (24 frames); the GBA went straight on
            out.extend([0x13, evidence_id(args[0]), 0x0C, PLATE_OPEN_WAIT])
            plate[0] = True
        elif op == 0x14:
            out.extend([0x14, 0x0C, PLATE_CLOSE_WAIT])
            plate[0] = False
        elif op == 0x12 and len(args) >= 2 and args[1] == 0:
            # a DS flash of step 0 keeps the screen as it is; the GBA would
            # wait for it to end for good (hung after "She pushed Mr. Hammer
            # off the stairs onto the fence!")
            stats['flash_step0_dropped'] = stats.get('flash_step0_dropped', 0) + 1
        elif op == 0x06:  # sound effect: DS uses (id, flag), GBA packs id<<8 | flag
            sid = SE_MAP.get(args[0], args[0])
            out.extend([0x06, ((sid & 0xFF) << 8) | (args[1] & 0xFF)])
        else:
            out.append(op)
            out.extend(args)

    def emit_g(j, ds_args=None):
        pos, kind, op, args = gcmds[j]
        gpos_to_out[pos] = len(out)
        if ds_auth(op, args):
            emitted.add(j)
            return
        out.append(op)
        if op == JUMP_IN_SECTION and not (args[0] & 0x80):
            dt = ds_args[1] // 2 if ds_args and len(ds_args) >= 2 and not (ds_args[0] & 0x80) else None
            patches.append((len(out) + 1, args[1] // 2, dt))
        out.extend(args)
        emitted.add(j)

    # DS fades to black and back with no GBA fade beside either of them
    ds_fade_pairs = set()
    fades = [(k, x) for k, x in enumerate(d) if x[1] == 'cmd' and x[2] == 0x12 and x[3]
             and x[3][0] >> 8 in (1, 2) and len(x[3]) >= 2 and x[3][1]]
    for (k1, x1), (k2, x2) in zip(fades, fades[1:]):
        if x1[3][0] >> 8 == 2 and x2[3][0] >> 8 == 1 and x1[0] not in d2g and x2[0] not in d2g \
                and not any(y[1] == 'text' for y in d[k1:k2]):
            # (not where the GBA has fades of its own between the commands the
            # two scripts share around the pair: those are kept)
            ga = max((d2g[y[0]] for y in d[:k1] if y[0] in d2g), default=-1)
            gb = min((d2g[y[0]] for y in d[k2:] if y[0] in d2g), default=len(gcmds))
            if not any(x[2] == 0x12 and x[3] and x[3][0] >> 8 in (1, 2) for x in gcmds[ga + 1:gb]):
                ds_fade_pairs.update((x1[0], x2[0]))

    def emit_locks_after(j):
        """The Japanese game locks Start and R (26 1) at the start of a
        location card and unlocks them (26 0) after it. The DS has the unlock
        but not the lock, and left to emit_batch the lock came right before the
        unlock, after the card: the court record and the save screen could be
        opened while the card typed. A GBA lock with no DS one beside it goes
        right after the GBA command before it, as in the Japanese script."""
        k = j + 1
        while k < len(gcmds) and k not in gmatched:
            if gcmds[k][2] == 0x26 and gcmds[k][3][:1] == (0,):
                break     # (an unlock of its own comes first: the order stays)
            if gcmds[k][2] == 0x26 and k not in emitted:
                emit_g(k)
                stats['lock_placed'] = stats.get('lock_placed', 0) + 1
            k += 1

    def current_bg():
        bg = None
        for pos, kind, op, a in parse(out, GBA_ARGS)[0]:
            if kind == 'cmd' and op == 0x1B and a:
                bg = a[0]
        return bg

    def scrolled_across(bg):
        """the background in force is bg and was scrolled (1D) since it was set"""
        last, scrolled = None, False
        for pos, kind, op, a in parse(out, GBA_ARGS)[0]:
            if kind != 'cmd':
                continue
            if op == 0x1B and a:
                last, scrolled = a[0] & 0x7FFF, False
            elif op == 0x1D:
                scrolled = True
        return last == bg and scrolled

    def current_person():
        who = None
        for pos, kind, op, a in parse(out, GBA_ARGS)[0]:
            if kind == 'cmd' and op == 0x1E and a:
                who = a[0]
        return who

    def emit_batch(js):
        """GBA-only commands that come between two DS ones. The GBA waits
        after each court pan (1A) are text-flow commands, which come from the
        DS, so pans inserted from the GBA lost theirs: several then started
        on the same frame and the person was left off-centre. Of pans with
        nothing between them only the last is kept (none if it ends where the
        camera already is), and it gets the GBA's wait back."""
        js = [j for j in js if j not in emitted and gba_only_ok(j)]
        # a GBA background change whose person (the 1E right before it) is
        # not shown, because the DS has no line for them, would leave the
        # person from before standing on that background (the judge on the
        # defense bench): it goes, with its name tag
        orphan = set()
        for k, j in enumerate(js):
            if gcmds[j][2] == 0x1B and j > 0 and gcmds[j - 1][2] == 0x1E and gcmds[j - 1][3][:1] != (0,) \
                    and (j - 1) not in emitted and (j - 1) not in js:
                orphan.add(k)
                if k + 1 < len(js) and js[k + 1] == j + 1 and gcmds[j + 1][2] == 0x0E:
                    orphan.add(k + 1)
        for k in sorted(orphan):
            j = js[k]
            gpos_to_out[gcmds[j][0]] = len(out)
            emitted.add(j)
            stats['orphan_bg'] = stats.get('orphan_bg', 0) + (gcmds[j][2] == 0x1B)
        js = [j for k, j in enumerate(js) if k not in orphan]
        # a close-up for a person the DS has no line for. 46 draws Phoenix's
        # (0) or Edgeworth's (1) bust-up behind the speed lines (1B 42) and
        # the 1E right before it is the face that talks over it. The Japanese
        # game had two close-ups in a row where the DS has one ("That is where
        # the killer was standing!": Edgeworth's, then Phoenix's): the second
        # one's face went with its line, but its bust-up was drawn behind
        # Edgeworth's face. It goes, with the switch-over from the close-up
        # before it (1F bust-up cleared, 26 0 / 26 1).
        closeup = set()
        for k, j in enumerate(js):
            if gcmds[j][2] != 0x46 or not gcmds[j][3]:
                continue
            who = 0x1E if gcmds[j][3][0] else 0x1D
            if j > 0 and gcmds[j - 1][2] == 0x1E and gcmds[j - 1][3][:1] == (who,) \
                    and (j - 1) not in emitted and (j - 1) not in js and current_person() != who:
                closeup.add(k)
                if k + 1 < len(js) and js[k + 1] == j + 1 and gcmds[j + 1][2] == 0x1B:
                    closeup.add(k + 1)
                b = k - 1
                while b >= 0 and gcmds[js[b]][2] in (0x1F, 0x26) and b not in orphan:
                    closeup.add(b)
                    b -= 1
        for k in sorted(closeup):
            j = js[k]
            gpos_to_out[gcmds[j][0]] = len(out)
            emitted.add(j)
            stats['closeup_dropped'] = stats.get('closeup_dropped', 0) + (gcmds[j][2] == 0x46)
        js = [j for k, j in enumerate(js) if k not in closeup]
        redraw = plan_redraw(js)
        for k in sorted(redraw):
            j = js[k]
            gpos_to_out[gcmds[j][0]] = len(out)
            emitted.add(j)
            stats['plan_redraw_dropped'] = stats.get('plan_redraw_dropped', 0) + 1
        js = [j for k, j in enumerate(js) if k not in redraw]
        pans = [k for k, j in enumerate(js) if gcmds[j][2] == 0x1A]
        drop = set()
        for a, b in zip(pans, pans[1:]):
            drop.update(k for k in range(a, b) if gcmds[js[k]][2] in (0x1A, 0x1B, 0x0E))
        if len(pans) > 1:
            last = pans[-1]
            after = [k for k in range(last + 1, len(js)) if gcmds[js[k]][2] == 0x1B]
            here = current_bg()
            if after and here is not None and gcmds[js[after[0]]][3][0] == here:
                end = after[0] + 1
                if end < len(js) and gcmds[js[end]][2] == 0x0E:   # its name tag
                    end += 1
                drop.update(k for k in range(last, end) if gcmds[js[k]][2] in (0x1A, 0x1B, 0x0E))
        for k, j in enumerate(js):
            if k in drop:
                gpos_to_out[gcmds[j][0]] = len(out)
                emitted.add(j)
                stats['pans_dropped'] = stats.get('pans_dropped', 0) + (gcmds[j][2] == 0x1A)
                continue
            if gcmds[j][2] == 0x1A:
                # a court pan the DS doesn't make (it cuts there): the DS's
                # pans are the ones made (see the unmatched DS commands below)
                gpos_to_out[gcmds[j][0]] = len(out)
                emitted.add(j)
                stats['gba_pan_dropped'] = stats.get('gba_pan_dropped', 0) + 1
                continue
            emit_g(j)
            stats['inserted_gba'] += 1

    # Character poses (1E person, talking, idle). Where the DS command lines up
    # with a GBA one for the same person, the GBA's own pose is used: the same
    # DS pose can stand for different GBA animations in different scenes (Maya
    # in the dark office, behind the glass...), and those animations place the
    # sprite differently. Other DS poses use what that DS pose stood for in
    # this section, else the chapter-wide map (learn_anim_map.py).
    #
    # The poses are lined up on their own (the commands around them can throw
    # the general alignment off by one, which gave a person the pose of the
    # line before or after: Gumshoe's walk-in animation replayed while he
    # talks). Where the GBA and DS sections show the same people in the same
    # order, pose n goes with pose n; otherwise poses are matched by person,
    # and a match is only taken when that GBA pose is one the DS pose stands
    # for somewhere in the game.
    pose_g = align_poses(gcmds, dcmds)
    sec_poses = collections.defaultdict(set)
    for x in gcmds:
        if x[2] == 0x1E and x[3] and x[3][0]:
            sec_poses[x[3][0]].update(x[3][1:3])
    # the background in force at each DS command (the DS uses the GBA's
    # background numbers): the same DS pose stands for a different GBA pose
    # at the witness stand and at the bench, behind the glass and in front
    dbg, bgnow = {}, None
    for pos, kind, op, args in d:
        if kind == 'cmd' and op == 0x1B and args:
            bgnow = 0xFF if args[0] == 0xFFF else args[0] & 0x7FFF
        dbg[pos] = bgnow
    # a person the DS shows before setting the background they are on (behind
    # a fade: the pose, then the background) is posed for that background:
    # Oldbag went back to the witness stand in her studio gate poses, drawn
    # full height over the stand (after "Dragging his foot... okay." and
    # "And I locked the main gate...")
    for k, (pos, kind, op, args) in enumerate(d):
        if kind == 'cmd' and op == 0x1E and args and args[0]:
            for pos2, kind2, op2, args2 in d[k + 1:]:
                if kind2 == 'text' or (kind2 == 'cmd' and op2 in (0x1E, 0x1A)):
                    break
                if kind2 == 'cmd' and op2 == 0x1B and args2:
                    dbg[pos] = 0xFF if args2[0] == 0xFFF else args2[0] & 0x7FFF
                    break
    local, last = {}, {}
    for pos, kind, op, args in d:
        if kind == 'cmd' and op == 0x1E and pos in pose_g:
            ga = pose_g[pos]
            for dv, gv in zip(args[1:3], ga[1:3]):
                local.setdefault((dbg[pos], args[0], dv), gv)
                local.setdefault((args[0], dv), gv)

    front_people = glass_front(gtoks, dtoks)

    def glass_ok(person, gv, bg):
        """not a pose drawn behind the glass for someone in front of it"""
        return not (bg == VISITORS_ROOM and (person & 0xFF) in front_people
                    and gv in GLASS.get(person & 0xFF, ()))

    def fits_bg(person, gv, bg):
        """the Japanese game shows this pose of the person on this background
        (or never shows the person there at all)"""
        k = (bg, person & 0xFF)
        return gv is None or k not in POSES_BG or gv in POSES_BG[k]

    def conv_anim(args, pos=None):
        res = conv_anim_raw(args, pos)
        if res is not None and len(res) >= 4 and res[1] and not all(ds_look(args[0], v) for v in args[1:3]):
            t, i = fix_pose_pair(res[1], res[2], res[3], args[1] == args[2])
            if (t, i) != (res[2], res[3]):
                stats['pose_pair_fixed'] = stats.get('pose_pair_fixed', 0) + 1
            res = [0x1E, res[1], t, i]
        return res

    def look_pick(person, v, bg, slot, pos):
        """The DS's expression (talking or idle animation alike, so the mouth
        moves when the DS's does), in the version of it drawn for this place:
        the GBA's own pose here if it looks the same, else the version the
        Japanese game shows on this background"""
        members = ds_look(person, v)
        members = [g for g in members if glass_ok(person, g, bg)] or members
        ga = pose_g.get(pos)
        if ga is not None and (ga[0] & 0xFF) == (person & 0xFF) and ga[1 + slot] in members:
            return ga[1 + slot]
        for key in ((bg, person, v), (person, v)):
            g = local.get(key)
            if g in members and (len(key) == 3 or fits_bg(person, g, bg)):
                return g
        k = (bg, person & 0xFF)
        if bg is not None and k in POSES_BG:
            onbg = [g for g in members if g in POSES_BG[k]]
            if onbg:
                chap = ANIM_MAP.get('%s:%x:%x' % (ANIM_TAG, person, v))
                return chap if chap in onbg else onbg[0]
            stats['look_elsewhere'] = stats.get('look_elsewhere', 0) + 1
        used = [g for g in members if g in CHAPTER_POSES.get(person, ())]
        if used:
            return used[0]
        g = LOOK_DS[(person & 0xFF, v)]
        return g if glass_ok(person, g, bg) else members[0]

    def conv_anim_raw(args, pos=None):
        person = args[0]
        if person and all(ds_look(person, v) for v in args[1:3]):
            ga = pose_g.get(pos)
            who = ga[0] if ga is not None and (ga[0] & 0xFF) == (person & 0xFF) else person
            res = [0x1E, who] + [look_pick(person, v, dbg.get(pos), s, pos) for s, v in enumerate(args[1:3])]
            if ga is not None and list(ga[1:3]) != res[2:4]:
                stats['ds_expression'] = stats.get('ds_expression', 0) + 1
            return res
        if pos in pose_g:
            return [0x1E] + list(pose_g[pos])
        if person == 0:
            return [0x1E] + list(args)
        res = [0x1E, person]
        bg = dbg.get(pos)
        for v in args[1:3]:
            # what the DS pose stands for on this background in this section,
            # else the version of it the game shows on this background (Maya
            # behind the glass, Edgeworth at the witness stand...), else what
            # it stands for in this section / this scene / the chapter
            chap = ANIM_MAP.get('%s:%x:%x' % (ANIM_TAG, person, v))
            votes = ANIM_VOTES.get((person, v), set())
            onbg = sorted(x for x in votes if bg is not None and (bg, person & 0xFF) in POSES_BG
                          and x in POSES_BG[(bg, person & 0xFF)])
            scene = sorted(votes & sec_poses.get(person, set()))
            gv = local.get((bg, person, v))
            if gv is None and onbg:
                gv = chap if chap in onbg else (local.get((person, v)) if local.get((person, v)) in onbg else onbg[0])
            if gv is None and local.get((person, v)) is not None and fits_bg(person, local[(person, v)], bg):
                gv = local[(person, v)]
            if gv is None and scene:
                scene_bg = [x for x in scene if fits_bg(person, x, bg)] or scene
                gv = chap if chap in scene_bg else scene_bg[0]
            if gv is None:
                gv = ANIM_MAP.get('%s:%x:%x' % (ANIM_TAG, person, v), ANIM_ANY.get((person, v)))
            if gv is not None and not glass_ok(person, gv, bg):
                gv = None
            if gv is None or (CHAPTER_POSES.get(person) and gv not in CHAPTER_POSES[person]):
                # never seen, or a pose of this person the chapter never uses (it
                # belongs to another setting): their last pose here, else their
                # most used pose in the chapter
                gv = last.get(person, CHAPTER_USUAL.get(person, ANIM_USUAL.get(person)))
            if gv is None:
                return None
            res.append(gv)
        stats['anim_guess'] = stats.get('anim_guess', 0) + (gv is not None and (person, v) not in local
                                                             and '%s:%x:%x' % (ANIM_TAG, person, v) not in ANIM_MAP)
        return res

    nextg = 0
    prev_ds_cmd, this_cmd = None, None
    for pos, kind, op, args in d:
        dpos_to_out[pos] = len(out)
        if kind == 'text':
            out.append(op)
            prev_ds_cmd = this_cmd = None
            continue
        prev_ds_cmd, this_cmd = this_cmd, (op, tuple(args))
        if op == 0x69 and tuple(args) == DS_PLATE_HIDE:
            if plate[0] is not False:      # (not when this section already hid it)
                out.append(0x14)           # this hide doesn't hold the DS script
                plate[0] = False
                stats['plate_hide'] = stats.get('plate_hide', 0) + 1
            continue
        if op == 0x69 and len(args) == 2 and args[0] == 0x62 and args[1] in DS_GAVELS:
            out.extend([GAVEL_MARK, DS_GAVELS[args[1]]])   # fix_gavel puts the GBA gavel here
            stats['gavels'] = stats.get('gavels', 0) + 1
            continue
        if op == 0x1E:
            conv = conv_anim(args, pos)
            if conv is not None:
                if pos in d2g:
                    j = d2g[pos]
                    emit_batch(range(nextg, j))
                    nextg = max(nextg, j)
                    dpos_to_out[pos] = gpos_to_out[gcmds[j][0]] = len(out)
                    emitted.add(j)
                    nextg = j + 1
                out.extend(conv)
                if len(conv) >= 3:
                    last[conv[1]] = conv[2]
                stats['anim_ds'] = stats.get('anim_ds', 0) + 1
                if pos in d2g:
                    emit_locks_after(d2g[pos])
                continue
        if pos in d2g:
            j = d2g[pos]
            emit_batch(range(nextg, j))  # GBA-only commands that come before this one
            nextg = max(nextg, j)
            dpos_to_out[pos] = len(out)   # (a jump here skips them, as the GBA's did)
            gop, gargs = gcmds[j][2], gcmds[j][3]
            if op == gop and (op == 0x36 or (op == JUMP_IN_SECTION and args and gargs
                                              and args[0] & 0x80 and gargs[0] & 0x80)):
                rec_pairs[gargs[0] if op == 0x36 else gargs[1]] = args[0] if op == 0x36 else args[1]
            if op in DS_ARGS_WIN:
                gpos_to_out[gcmds[j][0]] = len(out)
                out.append(op)
                out.extend(args)
                emitted.add(j)
            elif ds_auth(op, args):
                if not ds_auth(gop, gargs):
                    emit_g(j)          # a GBA fade the DS flash was paired with
                else:
                    gpos_to_out[gcmds[j][0]] = len(out)
                    emitted.add(j)
                emit_ds(op, args)
                stats['ds_fx'] = stats.get('ds_fx', 0) + 1
            elif ds_auth(gop, gargs):
                gpos_to_out[gcmds[j][0]] = len(out)
                emitted.add(j)
                emit_ds(op, args)      # the DS command in place of a GBA flash
            elif op == 0x12 and gop == 0x12 and args and gargs and args[0] >> 8 in (1, 2) \
                    and args[0] >> 8 == gargs[0] >> 8 and tuple(args) != tuple(gargs):
                # a fade at the DS's speed: the same numbers make a fade of the
                # same length in both games (measured), and the DS set its own
                # in places (Gumshoe's "Eeek!" fade-out takes twice as long)
                gpos_to_out[gcmds[j][0]] = len(out)
                out.append(0x12)
                out.extend(args)
                emitted.add(j)
                stats['ds_fade_speed'] = stats.get('ds_fade_speed', 0) + 1
            else:
                emit_g(j, args if op == gop else None)
            emit_locks_after(j)
            nextg = j + 1
            continue
        if op == 0x07 and choice_ids:          # English answer labels for this choice
            out.extend([0x5E] + list(choice_ids))
            stats['choice_labels'] = 1
        if ds_auth(op, args):
            emit_ds(op, args)
            stats['ds_fx'] = stats.get('ds_fx', 0) + 1
        elif op == 0x0B and args:
            out.extend([0x0B, ds_text_speed(args[0])])
            stats['unmatched_kept'] += 1
        elif op == 0x2F and len(args) >= 2 and args[0] in SPEECH_BUBBLES and args[1] == 1:
            # a speech bubble only the DS has: Edgeworth objects twice when
            # Dee Vasquez's first cross-examination runs dry (after the
            # judge's "I see... Very well."), the Japanese game once. The
            # DS's voice and flash were kept and its bubble dropped, so the
            # voice came over the judge still moving his mouth. The two
            # games number the bubbles alike (all 148 bubbles they share)
            out.extend([0x2F, args[0], 1])
            stats['ds_bubble'] = stats.get('ds_bubble', 0) + 1
        elif op == 0x12 and pos in ds_fade_pairs:
            # a fade to black and back that the Japanese script doesn't have
            # (the DS fades where the GBA cut, e.g. before Mia's "Not so fast,
            # Mr. Sahwit!"); only whole pairs with no line between them, so
            # the screen is as before once the pair is over
            out.append(0x12)
            out.extend(args)
            stats['ds_fade'] = stats.get('ds_fade', 0) + 1
        elif op in (0x0C, DS_WAIT) and args and not args[0] & 0x7FFF:
            # a wait of no frames (the GBA hung on it: Sal Manella's "Yeah,
            # FWIW, we took a break..." before "ROFL!")
            stats['wait0_dropped'] = stats.get('wait0_dropped', 0) + 1
        elif op in TEXT_CMDS or op in DS_KEEP or op == CENTRE:
            out.append(op)
            out.extend(args)
            stats['unmatched_kept'] += 1
        elif op == 0x39 and args and args[0] == 0x1F00:
            out.append(0x40)        # the point-at screen put away: the pointer goes
            stats['point_off'] = stats.get('point_off', 0) + 1
        elif op == 0x43 and args and args[0] in (0, 1):
            # the penalty bar hidden / shown (the DS hides it for a point-at
            # result's first lines)
            out.extend([0x43, args[0]])
            stats['ds_health_bar'] = stats.get('ds_health_bar', 0) + 1
        elif op == 0x1A and len(args) >= 4:
            # a court pan where the Japanese game cut: the DS's. Its last
            # number is the pose the person panned to is shown in (a DS
            # animation -> the GBA one drawn for the background panned to)
            dest = next((a[0] for p2, k2, o2, a in d if p2 > pos and k2 == 'cmd' and o2 == 0x1B and a), None)
            dest = None if dest is None else (0xFF if dest == 0xFFF else dest & 0x7FFF)
            anim = 0
            if args[2] and ds_look(args[2], args[3]):
                anim = look_pick(args[2], args[3], dest, 1, None)
            out.extend([0x1A, args[0], args[1], args[2], anim])
            stats['ds_pan'] = stats.get('ds_pan', 0) + 1
        elif op == 0x7A:
            # the DS's game over check, after a penalty in the scenes the DS
            # ends with a plain jump (2C) where the Japanese game's 0A checked
            # the marks: with none left the game over comes here, as on the DS
            # (after "Oh. Whoops. Wrong evidence." the judge's "Luckily for
            # you, I'm in a patient mood" is not said)
            out.extend([GAMEOVER_CHECK, args[0] if args else 0])
            stats['ds_gameover_check'] = stats.get('ds_gameover_check', 0) + 1
        elif op == DS_WAIT:
            # the DS pauses with the speaker's mouth closed: 0C with bit 15 (script_commands.c)
            out.extend([0x0C, 0x8000 | (args[0] & 0x7FFF)])
            stats['unmatched_kept'] += 1
        elif op == 0x1B and args and args[0] == 0xFFF and prev_ds_cmd and prev_ds_cmd[0] == 0x1E \
                and prev_ds_cmd[1][:1] == (0,):
            # the DS hides the person and blanks the picture for this line
            out.extend([0x1B, 0xFF])
            stats['ds_bg'] = stats.get('ds_bg', 0) + 1
        elif op == 0x1B and args and args[0] & 0x8000 and args[0] != 0xFFF and scrolled_across(args[0] & 0x7FFF):
            # the end of a scroll across a wide background: the DS then sets
            # the background "seen from its other end" (bit 15). On the GBA
            # that is another background, decompressed again over the picture
            # the scroll ended on (Studio Two's trailer warbled for two frames
            # after "No, that it does not."); the GBA's scroll ends there by
            # itself, as in the Japanese script
            stats['scroll_end_bg_dropped'] = stats.get('scroll_end_bg_dropped', 0) + 1
        elif op == 0x1B and args and args[0] != 0xFFF and (args[0] & 0x7FFF) < GBA_BG_COUNT:
            # a DS background change with no GBA one beside it: the DS
            # backgrounds have the GBA numbers, and the person the DS shows
            # next belongs on it (else e.g. the judge stood on the gavel)
            out.extend([0x1B, args[0]])
            stats['ds_bg'] = stats.get('ds_bg', 0) + 1
        else:
            stats['dropped_ds'] += 1
    # leftovers: insert before the final terminator if there is one
    tail = [j for j in range(len(gcmds)) if j not in emitted and gba_only_ok(j)]
    if tail:
        term = None
        if out and out[-1] == 0x0D:
            term = out.pop()
        emit_batch(tail)
        if term is not None:
            out.append(term)
    # A Japanese path the DS has no part of. After an unconditional jump (36)
    # the GBA section can go on with commands that only a jump record reaches:
    # Dee Vasquez's three talk topics in Studio Two's trailer jump to a check
    # of which topics are left (section 135) and, with some left, come back
    # to the end of the topic to fade back to her, slide the text box away
    # (1C 3) and hand back the investigation menu. The DS ends those topics
    # where the jump is and makes the check its own way, so nothing of the DS
    # pairs with the path or can stand for it; filtered like any GBA-only
    # commands (the fades, the pose, the text box and the waits are the DS's
    # elsewhere) only the 15 was left, and the game sat at the end of the
    # topic with Maya on screen and no menu: frozen. The path is ported as the
    # Japanese game has it, with the text box hidden before the fade-out (1C 1)
    # as before 1251 of the English script's 1336 fade-outs.
    g36 = [x for x in g if x[1] == 'cmd' and x[2] == 0x36]
    if g36 and g36[-1][0] in gpos_to_out:
        p36 = g36[-1][0]
        after = [x for x in g if x[0] > p36]
        i36 = gpos_to_out[p36]
        rest = parse(out[i36 + 2:], GBA_ARGS)[0] if out[i36:i36 + 1] == [0x36] else None
        if after and rest is not None and all(k == 'cmd' and op in (0x15, 0x0D) for p, k, op, a in rest) \
                and not any(x[1] != 'cmd' or x[2] in (0x08, 0x09, 0x0A, 0x35, 0x36) for x in after) \
                and any(x[2] == 0x1C and x[3][:1] == (3,) for x in after) \
                and not any(i > i36 + 1 for i, t, dt in patches):
            old = {op: i36 + 2 + p for p, k, op, a in rest}
            del out[i36 + 2:]
            new = {}
            for pos, kind, op, args in after:
                gpos_to_out[pos] = len(out)
                if op == 0x31 and args[:1] == (4,) and out[-2:] != [0x1C, 1]:
                    out.extend([0x1C, 1])
                new.setdefault(op, len(out))
                out.append(op)
                out.extend(args)
            remap = {i: new.get(op, len(out) - 1) for op, i in old.items()}
            dpos_to_out = {p: remap.get(o, o) if o > i36 + 1 else o for p, o in dpos_to_out.items()}
            stats['jp_return_path'] = stats.get('jp_return_path', 0) + 1
    # A DS ending in front of a Japanese jump to the shared one. Looking round
    # Gourd Lake's entrance (Turnabout Goodbyes, section F7), the Japanese
    # game jumps (36) to the ending it shares with section F6, which fades Maya
    # out and, by flag 98, puts Gumshoe back or nobody before handing back
    # the menu. The DS writes that ending into F7 itself, flag tests (35)
    # included; the tests have no Japanese counterpart there and went, so F7
    # faded Maya out, showed Gumshoe and then nobody, handed back the menu
    # and then jumped to the shared ending anyway, whose fade-out of a person
    # no longer there never ended: the game hung. With a jump of its own to
    # the shared ending, a section keeps only the DS's text box hide (1C 1)
    # from such an ending; the shared ending does the rest.
    if g36 and g36[-1][0] in gpos_to_out:
        p36 = g36[-1][0]
        i36 = gpos_to_out[p36]
        gtext = [x[0] for x in g if x[1] == 'text']
        dlast = max([x[0] for x in d if x[1] == 'text'] or [-1])
        if out[i36:i36 + 1] == [0x36] and gtext and p36 > gtext[-1] \
                and not any(x[1] == 'cmd' and x[2] == 0x36 and x[0] > dlast for x in d):
            items = parse(out[:i36], GBA_ARGS)[0]
            k = max([n for n, x in enumerate(items) if x[1] == 'text'] + [-1]) + 1
            while k < len(items) and items[k][1] == 'cmd' and items[k][2] in (0x01, 0x02, 0x03, 0x0B, 0x2D):
                k += 1
            span = items[k:]
            if span and all(x[1] == 'cmd' for x in span) and \
                    any(x[2] == 0x15 or (x[2] == 0x1C and x[3][:1] == (3,)) for x in span):
                s0 = span[0][0]
                keep = [0x1C, 1] if any(x[2] == 0x1C and x[3][:1] == (1,) for x in span) else []
                delta = len(keep) - (i36 - s0)
                out[s0:i36] = keep
                fix = lambda o: o if o < s0 else (s0 if o < i36 else o + delta)
                gpos_to_out = {p: fix(o) for p, o in gpos_to_out.items()}
                dpos_to_out = {p: fix(o) for p, o in dpos_to_out.items()}
                patches = [(fix(i), t, dt) for i, t, dt in patches]
                stats['ds_ending_before_jump'] = len(span)
    # A jump that waits for A (0A) ends many Japanese sections right after
    # their last line: one press closes the line and goes on. The DS ends
    # the same scenes with a page wait (02), then what comes after the line
    # (the text box hidden, a penalty, a sound) and a jump that doesn't wait
    # (2C). With the DS's wait in, the 0A waited a second time, on an empty
    # screen: after Edgeworth asks Cody to change his testimony (Turnabout
    # Samurai) the text box went and the game sat there, no arrow, until A
    # brought in "I took a few shots...". Such a 0A becomes a 2C (same
    # target, no wait). The same when the DS has put the line away before
    # the jump (the text box hidden, 1C 1, with no line after it): after
    # "(Maybe I should just listen to the testimony again.)" (Turnabout
    # Sisters, day 2) the DS hides the box and fades to April May without a
    # wait, and the Japanese 0A after the DS's fade waited for A on a screen
    # with nothing to read and no arrow.
    def text_since_wait(items, upto, shown=False):
        t = False
        for x in items:
            if x[0] >= upto:
                break
            if x[1] == 'text':
                t = True
            elif x[2] in (0x02, 0x07, 0x0A, 0x2D):
                t = False
            elif shown and x[2] == 0x1C and x[3] and x[3][0] == 1:
                t = False
        return t
    oitems = parse(out, GBA_ARGS)[0]
    for x in g:
        if x[1] == 'cmd' and x[2] == 0x0A and x[0] in gpos_to_out and text_since_wait(g, x[0]):
            o = gpos_to_out[x[0]]
            if out[o:o + 1] == [0x0A] and not text_since_wait(oitems, o, shown=True):
                out[o] = 0x2C
                stats['wait_jump_after_wait'] = stats.get('wait_jump_after_wait', 0) + 1
    # every GBA section starts with 00 (reset the text box and script state
    # for the new section); when the DS has a second 00 further on, the GBA's
    # could be paired with that one and the section started without it
    if gtoks and gtoks[0] == 0x00 and (not out or out[0] != 0x00):
        k = next((p for p, kind, op, a in parse(out, GBA_ARGS)[0] if kind == 'cmd' and op == 0x00), None)
        if k is not None:
            out = [0x00] + out[:k] + out[k + 1:]
            gpos_to_out = {g: (o + 1 if o < k else 0 if o == k else o) for g, o in gpos_to_out.items()}
            patches = [(i + 1 if i < k else i, t, dt) for i, t, dt in patches]
            dpos_to_out = {p: (o + 1 if o < k else 0 if o == k else o) for p, o in dpos_to_out.items()}
            stats['start_00'] = 1
    return out, gpos_to_out, patches, stats, dpos_to_out, rec_pairs


def apply_fixups(dtoks, fixes):
    """DS wording that refers to the touch screen -> GBA controls (gba_fixups.json)"""
    if not fixes:
        return dtoks
    import pseudo
    s = pseudo.to_pseudo(list(dtoks), DS_ARGS)
    for old, new in fixes:
        if old not in s:
            raise ValueError('fixup not found: ' + old)
        s = s.replace(old, new)
    return pseudo.from_pseudo(s)


# The judge's gavel. The GBA shows it with three background pictures (raised,
# swinging, down) and plays the slam sound and the shake itself:
#   1B 2F, 0C 5, 1B 1B, 0C 1, 1B 1C, 06 3A01, 27 A 1, 0C 3C   (one bang)
# and a longer run for three bangs. The DS plays its gavel with its own
# animation command (69 62 111 for one bang, 69 62 113 for three), which
# brings the sound and the shake with it and is not ported. The merge marks
# where the DS bangs the gavel; each mark gets the GBA gavel exactly as the
# GBA plays it, and gavel pictures the merge placed anywhere else are taken
# out (they were matched to the wrong lines in places). Who is shown after
# the gavel then follows the DS, on the right background.
GAVEL_BGS = {0x2F, 0x1B, 0x1C}
GAVEL_PARTS = {0x0C, 0x06, 0x27}
GAVEL_MARK = 0x7F                        # placeholder command between merge and fix_gavel
DS_GAVELS = {0x111: 1, 0x113: 3}
# The pictures and sounds are the GBA's, timed as the DS bangs its gavel
# (recorded frame by frame, from the DS's change to the gavel picture): the
# gavel comes down 32 frames in, three bangs come 22 frames apart, and the
# scene goes on 69 frames (one bang) or 114 frames (three bangs) in. The
# GBA brought the gavel down 3 frames sooner, held the last bang 60 frames
# (the DS 40: its gavel was 20 and 34 frames longer) and spaced three bangs
# 30 frames apart to fit its three-bang sound (33 frames between bangs), so
# three bangs now play the one-bang sound at each bang.
GAVEL_GBA = {
    1: [0x1B, 0x2F, 0x0C, 8, 0x1B, 0x1B, 0x0C, 1, 0x1B, 0x1C, 0x06, 0x3A01, 0x27, 0xA, 1, 0x0C, 0x26],
    3: [0x1B, 0x2F, 0x0C, 8, 0x1B, 0x1B, 0x0C, 1, 0x1B, 0x1C, 0x06, 0x3A01, 0x27, 0xE, 1, 0x0C, 7,
        0x1B, 0x1B, 0x1B, 0x1C, 0x06, 0x3A01, 0x27, 0xE, 1, 0x0C, 7,
        0x1B, 0x1B, 0x1B, 0x1C, 0x06, 0x3A01, 0x27, 0xA, 1, 0x0C, 0x27],
}
GAVEL_ARGS = {**GBA_ARGS, GAVEL_MARK: 1}


def gavel_runs(toks):
    """(start, end, background count) of each gavel in a GBA section"""
    items, _ = parse(toks, GBA_ARGS)
    runs, i = [], 0
    while i < len(items):
        pos, kind, op, a = items[i]
        if kind == 'cmd' and op == 0x1B and a[0] == 0x2F:
            j, n = i, 0
            while j < len(items) and items[j][1] == 'cmd' and (
                    (items[j][2] == 0x1B and items[j][3][0] in GAVEL_BGS) or items[j][2] in GAVEL_PARTS):
                n += items[j][2] == 0x1B
                j += 1
            end = items[j][0] if j < len(items) else len(toks)
            runs.append((pos, end, n))
            i = j
        else:
            i += 1
    return runs


def fix_gavel(out, gtoks):
    """GBA gavel at each DS gavel mark; returns (tokens, old->new position list, note)"""
    items, _ = parse(out, GAVEL_ARGS)
    edits, note = [], None
    for q, (pos, kind, op, a) in enumerate(items):
        if kind != 'cmd':
            continue
        if op == GAVEL_MARK:
            end = pos + 2
            # the DS holds on its gavel picture; the GBA gavel ends with its own hold
            if q + 1 < len(items) and items[q + 1][1] == 'cmd' and items[q + 1][2] == 0x0C:
                end = items[q + 1][0] + 2
            edits.append((pos, end, list(GAVEL_GBA[a[0]])))
        elif op == 0x1B and a[0] in GAVEL_BGS:
            if not edits or edits[-1][1] <= pos:
                edits.append((pos, pos + 2, []))
    marks = [a[0] for p, k, op, a in items if k == 'cmd' and op == GAVEL_MARK]
    gba = [3 if n > 3 else 1 for s, e, n in gavel_runs(gtoks)]
    if marks != gba:
        note = 'gavels: DS %s, GBA %s' % (marks, gba)
    new, f, last = [], [0] * (len(out) + 1), 0
    for start, end, rep in edits:
        for p in range(last, start):
            f[p] = len(new) + p - last
        new += out[last:start]
        for p in range(start, end):
            f[p] = len(new)
        new += rep
        last = end
    for p in range(last, len(out) + 1):
        f[p] = len(new) + p - last
    new += out[last:]
    return new, f, note


# Fades. On the GBA a fade to black (12, mode 2) darkens every layer, the
# text box and its letters included, so the GBA fades back in (mode 1)
# before a line is read. The DS darkens only the picture and sometimes fades
# back in only after a narration; merged in that order the narration ran on
# a black screen. A line printed in the dark is fine when the fade-in follows
# before the reader has to press on ("To be continued.") and the GBA does the
# same in that section; otherwise a fade-in goes just before it: the next one
# is moved there when the GBA section never shows text in the dark, else a
# new one is added.
FADE_IN = [0x12, 0x101, 1, 0x1F]


def starts_dark(toks):
    """the section fades in before its first line: it begins on a black screen"""
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind == 'text':
            return False
        if kind == 'cmd' and op == 0x12 and a and a[0] >> 8 in (1, 2):
            return a[0] >> 8 == 1
    return False


def dark_runs(toks, dark=False):
    """(position of the first text printed while faded to black, needs a fade-in)"""
    items, _ = parse(toks, GBA_ARGS)
    res, prev_text = [], False
    for q, (pos, kind, op, a) in enumerate(items):
        if kind == 'text':
            if dark and not prev_text:
                bad = True
                for pos2, kind2, op2, a2 in items[q:]:
                    if kind2 == 'cmd' and op2 in (0x02, 0x2D, 0x0D):   # page break / wait for A / end
                        break
                    if kind2 == 'cmd' and op2 == 0x12 and a2 and a2[0] >> 8 == 1:
                        bad = False
                        break
                res.append((pos, bad))
            prev_text = True
            continue
        if kind == 'cmd' and op == 0x12 and a:
            dark = {1: False, 2: True}.get(a[0] >> 8, dark)
        if not (kind == 'cmd' and op in (0x01, 0x03, 0x0B, 0x0C)):
            prev_text = False
    return res


def fix_dark(out, gtoks):
    f = list(range(len(out) + 1))
    start = starts_dark(gtoks)
    gba_dark = bool(dark_runs(gtoks, start))   # the GBA itself prints some line in the dark here
    notes = []
    while True:
        runs = [p for p, bad in dark_runs(out, start) if bad or not gba_dark]
        if not runs:
            break
        at = runs[0]
        items, _ = parse(out, GBA_ARGS)
        nxt = next((x for x in items if x[0] > at and x[1] == 'cmd' and x[2] == 0x12 and x[3] and x[3][0] >> 8 in (1, 2)), None)
        if not gba_dark and nxt is not None and nxt[3][0] >> 8 == 1:
            p = nxt[0]
            out = out[:at] + out[p:p + 4] + out[at:p] + out[p + 4:]
            f = [q + 4 if at <= q < p else (at if p <= q < p + 4 else q) for q in f]
            notes.append('moved')
        else:
            out = out[:at] + FADE_IN + out[at:]
            f = [q + 4 if q >= at else q for q in f]
            notes.append('added')
        if len(notes) > 20:
            return out, f, 'fade loop'
    # a fade-in on a bright screen starts from black: drop the ones the moves
    # above left behind (unless the GBA section has such a fade itself)
    if notes and not bright_fade_ins(gtoks):
        for p in reversed(bright_fade_ins(out, 'dark' if start else None)):
            out = out[:p] + out[p + 4:]
            f = [q - 4 if q >= p + 4 else (p if q >= p else q) for q in f]
            notes.append('dropped')
    return out, f, ('fade-in %s before lines in the dark' % ','.join(notes)) if notes else None


def bright_fade_ins(toks, start=None):
    """fade-ins (12, mode 1) run while the screen is known to be bright"""
    state, res = start, []
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind == 'cmd' and op == 0x12 and a:
            m = a[0] >> 8
            if m == 1:
                if state == 'bright':
                    res.append(pos)
                state = 'bright'
            elif m == 2:
                state = 'dark'
    return res


# Who is shown on which background. Every line is checked against the
# person / background pairs the GBA itself shows lines with; when a line
# would put someone on a background the GBA never shows them on, the GBA
# background changes merged in since the previous line (strays from GBA
# lines the DS words differently) are taken out, latest first, with their
# name tags (unless the tag names the person shown), until the pair is one
# the GBA uses.
SEEN_PAIRS = None


def text_states(toks):
    """(first text position, background, person, [(pos, op, args) commands since the previous text])"""
    bg = person = None
    res, since, intext = [], [], False
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind == 'text':
            if not intext:
                res.append((pos, bg, person, since))
                since = []
            intext = True
            continue
        if op not in (0x01, 0x03, 0x0B, 0x0C):
            intext = False
        since.append((pos, op, a))
        if op == 0x1B and a:
            bg = a[0]
        elif op == 0x1E and a:
            person = a[0]
    return res


def seen_pairs(gdir):
    global SEEN_PAIRS
    if SEEN_PAIRS is None:
        SEEN_PAIRS = set()
        for f in glob.glob(os.path.join(gdir, 'scenario_*.phscr')):
            b, n, offs = load(f)
            for x in section_bounds(b, offs):
                if x:
                    SEEN_PAIRS |= {(bg, pe) for p, bg, pe, c in text_states(tokens(b, *x))}
    return SEEN_PAIRS


def fix_pairs(out, seen):
    f = list(range(len(out) + 1))
    removed = 0
    for _ in range(50):
        bad = None
        prev_bg = None
        for pos, bg, pe, since in text_states(out):
            if bg is not None and pe not in (None, 0) and (bg, pe) not in seen:
                bad = (pos, bg, pe, since, prev_bg)
                break
            prev_bg = bg
        if bad is None:
            break
        pos, bg, pe, since, prev_bg = bad
        bgs = [q for q, (p, op, a) in enumerate(since) if op == 0x1B]
        # background in force before this run of commands
        cut = None
        for k in range(len(bgs) - 1, -1, -1):
            rest = [since[q][2][0] for q in bgs[:k]]
            now = rest[-1] if rest else prev_bg
            if now is not None and (now, pe) in seen:
                cut = bgs[k:]
                break
        if cut is None:
            break
        drop = []
        for q in cut:
            drop.append((since[q][0], 2))
            # its name tag goes too, unless it names the person shown
            if q + 1 < len(since) and since[q + 1][1] == 0x0E and (since[q + 1][2][0] >> 8) & 0x7F != pe:
                drop.append((since[q + 1][0], 2))
        for p, n in sorted(drop, reverse=True):
            out = out[:p] + out[p + n:]
            f = [x - n if x >= p + n else (p if x >= p else x) for x in f]
            removed += 1
    return out, f, ('%d stray background commands removed' % removed) if removed else None


# Each GBA pose is drawn for the place it is used in (behind the detention
# center glass, at the witness stand, at the prosecution bench...): the same
# person's poses for another place sit higher or lower or further across, so
# showing one there makes the character jump. A pose the Japanese game never
# shows on the background in force when the line is typed is replaced by the
# person's last pose on that background in the section (the DS's extra
# expression change is dropped), else by their usual pose there.
SEEN_POSES = None


def seen_poses(gdir):
    global SEEN_POSES
    if SEEN_POSES is None:
        SEEN_POSES = collections.defaultdict(collections.Counter)
        for f in glob.glob(os.path.join(gdir, 'scenario_*.phscr')):
            b, n, offs = load(f)
            for x in section_bounds(b, offs):
                if not x:
                    continue
                bg = pose = None
                intext = False
                for pos, kind, op, a in parse(tokens(b, *x), GBA_ARGS)[0]:
                    if kind == 'text':
                        if not intext and bg is not None and pose and pose[0]:
                            SEEN_POSES[(bg, pose[0])][pose[1:]] += 1
                        intext = True
                        continue
                    if op not in (0x01, 0x03, 0x0B, 0x0C):
                        intext = False
                    if op == 0x1B and a:
                        bg = a[0] & 0x7FFF
                    elif op == 0x1E and a:
                        pose = (a[0] & 0xFF, a[1], a[2])
    return SEEN_POSES


def fix_scene_poses(out, seen, front=(), gt=None, gmap=None):
    """A pose the Japanese game never shows on this background goes to its
    version for this background (the same expression drawn at the witness
    stand, behind the glass...). For someone in front of the visitor's room
    glass (glass_front) the versions drawn behind it don't count; for
    someone behind it, only those count (the others come down over the
    counter: Maya's "I don't believe it!" in Turnabout Sisters).

    A pose drawn further down the screen than any the Japanese game shows for
    this person here, where all of those end above the bottom (a desk in
    front: the witness stand, the benches), never stays: the person would be
    drawn over the desk (Lotta Hart's crossed arms at the witness stand were
    her Gourd Lake ones, in front of the stand). It goes to the version of
    that expression the Japanese game pairs with the same talking or idle
    animation here; with none, to the pose the Japanese game shows at this
    point of the section (gt: its tokens, gmap: their places in out).

    Where the section shows a person before setting a background (a talk in
    the room the player is in), the Japanese section's own poses for them
    there stand for the place, for the desk check only: Maya's "Well, I'd
    say a photograph is pretty good proof!" in the visitor's room (Turnabout
    Goodbyes) came down over the counter."""
    out = list(out)
    vals = {k: set(v for pr in c for v in pr) for k, c in seen.items()}
    allseen = seen
    seen = dict(seen)
    for person, glass in GLASS.items():
        k = (VISITORS_ROOM, person)
        if k not in vals:
            continue
        if person in front:
            keep = collections.Counter({pr: n for pr, n in seen[k].items() if not set(pr) & glass})
        else:
            keep = collections.Counter({pr: n for pr, n in seen[k].items() if set(pr) <= glass})
        if keep:
            seen[k] = keep
            vals[k] = set(v for pr in keep for v in pr)
        else:
            del seen[k], vals[k]
    if gt is not None:
        bgj = None
        own = collections.defaultdict(collections.Counter)
        for p, kind, op, a in parse(gt, GBA_ARGS)[0]:
            if kind == 'cmd' and op == 0x1B and a:
                bgj = a[0] & 0x7FFF
            elif kind == 'cmd' and op == 0x1E and a and a[0] & 0xFF and bgj is None:
                own[(None, a[0] & 0xFF)][(a[1], a[2])] += 1
        for k, c in own.items():
            seen[k] = c
            vals[k] = set(v for pr in c for v in pr)

    def desk(k):
        """the lowest row the Japanese game's poses of this person reach here,
        if they all end above the bottom of the screen"""
        own = [BOTTOMS.get((k[1], v)) for v in vals[k] if v]
        own = [b for b in own if b is not None]
        return max(own) if own and max(own) < 150 else None

    jp_same = set()
    if gt is not None:
        for p, kind, op, a in parse(gt, GBA_ARGS)[0]:
            if kind == 'cmd' and op == 0x1E and a and a[0] & 0xFF:
                jp_same.add((a[0] & 0xFF, a[1]))
                jp_same.add((a[0] & 0xFF, a[2]))

    def over_desk(k, g):
        if (k[1], g) in jp_same:
            return False        # the Japanese game shows it here itself (Yanni Yogi asleep)
        d = desk(k)
        b = BOTTOMS.get((k[1], g))
        return d is not None and b is not None and g not in vals[k] and b > d + FRONT_SLACK

    def place_version(k, g, idle):
        """g's version here: the Japanese game shows g as the idle (talking)
        animation with talking (idle) animation x elsewhere and pairs x's
        look with y here -> y (the other role if that finds nothing)"""
        person = k[1]
        for role in ((True, False) if idle else (False, True)):
            votes = collections.Counter()
            for (bg2, p2), c in allseen.items():
                if p2 != person or (bg2, p2) == k:
                    continue
                for (t1, i1), n in c.items():
                    if t1 == i1:
                        continue
                    for (t2, i2), n2 in seen[k].items():
                        if role and i1 == g and same_look(person, t1, t2):
                            votes[i2] += n * n2
                        if not role and t1 == g and same_look(person, i1, i2):
                            votes[t2] += n * n2
            if votes:
                return votes.most_common(1)[0][0]
        return None

    def desk_version(k, g):
        """the same expression drawn for this desk: a version of g's look
        that ends at the top of the desk, even one the Japanese game never
        uses (Lotta Hart's bowed head at the witness stand)"""
        d = desk(k)
        c = LOOK_CLS.get((k[1], g))
        if d is None or c is None:
            return None
        fit = [(abs(BOTTOMS[(k[1], m)] - d), m) for m in LOOK_MEMBERS.get((k[1], c), ())
               if m != g and BOTTOMS.get((k[1], m)) is not None and BOTTOMS[(k[1], m)] <= d + FRONT_SLACK]
        return min(fit)[1] if fit else None

    def desk_pose(k, t, i, pos):
        """(t, i) with each part drawn over the desk replaced (see above): by
        the same expression drawn for the desk, else by the Japanese game's
        pairing; a silent pose (t == i) stays silent"""
        nt = (desk_version(k, t) or place_version(k, t, t == i)) if over_desk(k, t) else t
        ni = (desk_version(k, i) or place_version(k, i, True)) if over_desk(k, i) else i
        if t == i and ni is not None:
            nt = ni
        if nt is None or ni is None:
            jp = jp_pose_at(pos, k[1])
            if jp and jp[1] in vals[k] and jp[2] in vals[k]:
                return jp[1], jp[2]
            return good.get(k) or seen[k].most_common(1)[0][0]
        return nt, ni

    jp_poses = []
    if gt is not None and gmap:
        for p, kind, op, a in parse(gt, GBA_ARGS)[0]:
            if kind == 'cmd' and op == 0x1E and a and a[0] & 0xFF and p in gmap:
                jp_poses.append((gmap[p], (a[0] & 0xFF, a[1], a[2])))
        jp_poses.sort()

    def jp_pose_at(pos, person):
        mine = [pr for o, pr in jp_poses if pr[0] == person]
        before = [pr for o, pr in jp_poses if pr[0] == person and o <= pos]
        return before[-1] if before else (mine[0] if mine else None)

    bg = cur = None
    good = {}
    fixed = 0
    intext = False
    fresh = False
    for pos, kind, op, a in parse(out, GBA_ARGS)[0]:
        if kind == 'text':
            fresh = False
        # (a timed wait too: a pose held through it, a plate coming up,
        # shows; the desk check only, as at the waits for a button)
        shown = (kind == 'text' and not intext) or (kind == 'cmd' and op in (0x02, 0x2D, 0x2E, 0x15, 0x0C))
        if shown and bg is None and cur and cur[0] and (None, cur[0]) in vals:
            # no background set yet: the desk check only (see above)
            k = (None, cur[0])
            if over_desk(k, cur[1]) or over_desk(k, cur[2]):
                t, i = desk_pose(k, cur[1], cur[2], cur[3])
                if (t, i) != (cur[1], cur[2]):
                    out[cur[3] + 2], out[cur[3] + 3] = t, i
                    cur = (cur[0], t, i, cur[3])
                    fixed += 1
        if shown and bg is not None and cur and cur[0]:
            k = (bg, cur[0])
            t, i = cur[1], cur[2]
            # at a wait with no line, only a pose drawn over the desk
            # (otherwise as before: checked where its line starts)
            check = kind == 'text' or (k in vals and (over_desk(k, t) or over_desk(k, i)))
            if check and k in vals and (cur[1] not in vals[k] or cur[2] not in vals[k]):
                if all((cur[0], g) in LOOK_CLS for g in cur[1:3]):
                    # a known expression (the DS's): only its own version
                    # for this place, if the Japanese game has one here;
                    # else it stays (drawn in the same place: offplace check)
                    t, i = [g if g in vals[k] else next((m for m in sorted(vals[k]) if same_look(cur[0], g, m)), g)
                            for g in cur[1:3]]
                else:
                    t, i = good.get(k) or seen[k].most_common(1)[0][0]
                if over_desk(k, t) or over_desk(k, i):
                    t, i = desk_pose(k, t, i, cur[3])
            if k in vals and (t, i) != (cur[1], cur[2]):
                out[cur[3] + 2], out[cur[3] + 3] = t, i
                cur = (cur[0], t, i, cur[3])
                fixed += 1
            if k in vals and kind == 'text':
                good[k] = (cur[1], cur[2])
        if kind == 'text':
            intext = True
            continue
        if op not in (0x01, 0x03, 0x0B, 0x0C):
            intext = False
        if op == 0x1B and a:
            bg = a[0] & 0x7FFF
            # a pose set just before the background change shows on the new
            # background while it comes in (a statement after a Hold it!
            # conversation fades in on it: Lotta over the witness stand)
            if fresh and cur and cur[0]:
                k = (bg, cur[0])
                if k in vals and (over_desk(k, cur[1]) or over_desk(k, cur[2])):
                    t, i = desk_pose(k, cur[1], cur[2], cur[3])
                    out[cur[3] + 2], out[cur[3] + 3] = t, i
                    cur = (cur[0], t, i, cur[3])
                    fixed += 1
        elif op == 0x1E and a:
            cur = (a[0] & 0xFF, a[1], a[2], pos)
            fresh = True
        if op in (0x02, 0x2D, 0x2E, 0x15):
            fresh = False
    return out, ('%d poses from another place replaced' % fixed) if fixed else None


POSE_HEADS = None   # (person, animation) -> (head centre x, head top y), measured in the game
JP_TRANS = None


def pose_events(toks, start_bg=None):
    """Each pose command with the one shown just before it (same person, same
    view) and whether that one was showing its idle animation by then: the
    engine switches to idle while it waits for a button (02, 07, 0A, 2D, and 15 between statements) and
    back to talking when a page break (02) goes on to the next page. The GBA
    sets a person and then their background (1E, 1B); that background change
    starts a new view unless it is the one already shown. start_bg: the
    background the section starts on, if known."""
    ev = []
    cur = None
    text = False   # True: the previous pose is on its idle animation
    bg = start_bg
    reset = False
    sig = None     # the last command that takes time or changes the picture
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind == 'text':
            sig = 'text'
            continue
        if op in (0x07, 0x0A, 0x2D, 0x15):
            text = True
        elif op == 0x02:
            text = False
        if op == 0x1B and a and sig == 0x1E and ev and ev[-1][0] is not None:
            new_bg = a[0] & 0x7FFF
            if new_bg != bg:          # a new view: the pose just set starts it
                ev[-1][4] = None
                ev[-1][7] = False
                reset = True
            bg = new_bg
            ev[-1][6] = bg
        elif op in (0x1B, 0x1A):
            cur = None
            reset = True
            if op == 0x1B and a:
                bg = a[0] & 0x7FFF
        elif op == 0x1E and a:
            e = [pos, a[0] & 0xFF, a[1], a[2], None, text, bg, not ev and not reset]
            if a[0] & 0xFF and cur is not None and cur[1] == e[1]:
                e[4] = cur
            ev.append(e)
            cur = e if a[0] & 0xFF else None
            text = False
        if op not in BG_ORDER_FREE:
            sig = op
    return ev


def end_state(toks):
    """(person, talking, idle, on idle, background) shown when the section
    ends, if nobody was cleared and no other view came after the last pose"""
    ev = pose_events(toks)
    st = None
    sig = None
    bg = None
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind == 'text':
            sig = 'text'
            continue
        if op in (0x07, 0x0A, 0x2D, 0x15) and st:
            st = st[:3] + (True,) + st[4:]
        elif op == 0x02 and st:
            st = st[:3] + (False,) + st[4:]
        if op == 0x1B and a and sig == 0x1E and st:
            bg = a[0] & 0x7FFF
            st = st[:4] + (bg,)
        elif op in (0x1B, 0x1A):
            st = None
            if op == 0x1B and a:
                bg = a[0] & 0x7FFF
        elif op == 0x1E and a:
            st = (a[0] & 0xFF, a[1], a[2], False, bg) if a[0] & 0xFF else None
        if op not in BG_ORDER_FREE:
            sig = op
    return st


JP_POSES_ALL = None


def jp_poses_all(gdir):
    """(background, person) -> every animation the GBA script gives them there"""
    global JP_POSES_ALL
    if JP_POSES_ALL is None:
        JP_POSES_ALL = collections.defaultdict(set)
        for f in glob.glob(os.path.join(gdir, 'scenario_*.phscr')):
            b, n, offs = load(f)
            for x in section_bounds(b, offs):
                if x:
                    for pos, p, t, i, prev, text, bg, clean in pose_events(tokens(b, *x)):
                        if p and bg is not None:
                            JP_POSES_ALL[(bg, p)].update((t, i))
    return JP_POSES_ALL


def jp_transitions(gdir):
    """Changes from one animation to another that the GBA script makes: the
    pose before (its idle one after text, else its talking one) to the new
    talking animation, and each talking animation to its idle partner."""
    global JP_TRANS
    if JP_TRANS is None:
        JP_TRANS = set()
        for f in glob.glob(os.path.join(gdir, 'scenario_*.phscr')):
            b, n, offs = load(f)
            carry = None
            for x in section_bounds(b, offs):
                if not x:
                    carry = None
                    continue
                toks = tokens(b, *x)
                for k, (pos, p, t, i, prev, text, bg, clean) in enumerate(pose_events(toks, carry[4] if carry else None)):
                    if not p:
                        continue
                    JP_TRANS.add((p, t, i))
                    if prev:
                        JP_TRANS.add((p, prev[3] if text else prev[2], t))
                    elif clean and carry and carry[0] == p:   # on from the section before
                        JP_TRANS.add((p, carry[2] if (carry[3] or text) else carry[1], t))
                carry = end_state(toks)
    return JP_TRANS


def moves(p, a, b):
    """True when going from animation a to b moves the head 4 pixels or more"""
    global POSE_HEADS
    if POSE_HEADS is None:
        hp = os.path.join(os.path.dirname(__file__), 'pose_heads.json')
        POSE_HEADS = {tuple(int(v, 16) for v in k.split(':')): h for k, h in json.load(open(hp)).items()}
    ha, hb = POSE_HEADS.get((p, a)), POSE_HEADS.get((p, b))
    return bool(ha and hb and (abs(ha[0] - hb[0]) >= 4 or abs(ha[1] - hb[1]) >= 4))


def fix_moving_poses(out, gdir, carry=None):
    """A DS expression the GBA has no line for can put a character in a pose
    the GBA never goes to from the one before (or never leaves to the next
    one), and where the two are drawn with the head in another place the
    character jumps on screen. Such a pose is replaced by one of the
    person's GBA poses that the GBA itself goes to from the previous pose and
    on to the next (the same kind: talking or silent), if there is one."""
    out = list(out)
    jt = jp_transitions(gdir)
    pairs = jp_pairs()[0]
    def ok(p, a, b):
        return a == b or (p, a, b) in jt or not moves(p, a, b)
    ev = pose_events(out, carry[4] if carry else None)
    if ev and ev[0][7] and carry and carry[0] == ev[0][1]:
        # the section goes on from the one before with the same person shown
        ev[0][4] = [None, carry[0], carry[1], carry[2], None, None, None, False]
        ev[0][5] = ev[0][5] or carry[3]
    fixed = 0
    for k, e in enumerate(ev):
        pos, p, t, i, prev, text, bg, clean = e
        if not p:
            continue
        here = jp_poses_all(gdir).get((bg, p)) if bg is not None else None
        nxt = ev[k + 1] if k + 1 < len(ev) and ev[k + 1][4] is e else None
        def score(t2, i2):
            src = (prev[3] if text else prev[2]) if prev else None
            res = []
            if src is not None:
                res.append(ok(p, src, t2) + ((p, src, t2) in jt))
            if nxt is not None:
                n_src = i2 if nxt[5] else t2
                res.append(ok(p, n_src, nxt[2]) + ((p, n_src, nxt[2]) in jt))
            return res
        now = score(t, i)
        if not now or all(v >= 1 for v in now):
            continue
        best = None
        known = (p, t) in LOOK_CLS and (p, i) in LOOK_CLS
        for (t2, i2), cnt in pairs.get(p, {}).items():
            if (t2 == i2) != (t == i):
                continue
            if known and not (same_look(p, t, t2) and same_look(p, i, i2)):
                continue      # a known expression (the DS's) is only swapped for its own version
            if here is not None and not (t2 in here and i2 in here):
                continue      # drawn for another place
            sc = score(t2, i2)
            if all(v >= (1 if here is not None else 2) for v in sc):
                key = (sum(sc), cnt)
                if best is None or key > best[0]:
                    best = (key, t2, i2)
        if best:
            out[pos + 2], out[pos + 3] = best[1], best[2]
            e[2], e[3] = best[1], best[2]
            fixed += 1
    return out, ('%d poses that jumped replaced' % fixed) if fixed else None


BG_ORDER_FREE = {0x0E, 0x1C, 0x06, 0x27}   # name tag, text box, sound, shake: take no time


def bg_then_person(toks):
    """(position of 1B, position of the 1E after it, bg, shown, new) where a
    background change is followed straight away by a different person"""
    items = parse(toks, GBA_ARGS)[0]
    res, shown = [], None
    for j, (pos, kind, op, a) in enumerate(items):
        if kind != 'cmd':
            continue
        if op == 0x1B and a:
            jj = j + 1
            while jj < len(items) and items[jj][1] == 'cmd' and items[jj][2] in BG_ORDER_FREE:
                jj += 1
            if jj < len(items) and items[jj][1] == 'cmd' and items[jj][2] == 0x1E:
                new = items[jj][3][0] & 0xFF
                if shown and new != shown:       # another person, or nobody
                    res.append((pos, items[jj][0], a[0], shown, new))
        if op == 0x1E and a:
            shown = (a[0] & 0xFF) or None
        elif op == 0x1A and len(a) > 2:
            shown = a[2] & 0xFF
    return res


def fix_bg_order(out, gtoks):
    """The GBA sets the new person before the new background (1E, then 1B): a
    background change makes the script wait a few frames, so with the DS's
    order (1B, then 1E) the person from before stood on the new background
    for about 10 frames (Phoenix in front of the judge's bench). Where the
    GBA script itself doesn't do it, the person now comes first."""
    out = list(out)
    f = list(range(len(out) + 1))
    jp = set(x[2:] for x in bg_then_person(gtoks))
    n = 0
    for p1b, p1e, bg, shown, new in reversed(bg_then_person(out)):
        if (bg, shown, new) in jp or (new == 0 and (a_bg := bg & 0x7FFF) == 0xFF):
            continue
        seg = out[p1e:p1e + 4] + out[p1b:p1e]
        old_idx = list(range(p1e, p1e + 4)) + list(range(p1b, p1e))
        out[p1b:p1e + 4] = seg
        for new_pos, o in enumerate(old_idx, p1b):
            f[o] = new_pos
        n += 1
    return out, f, ('%d person changes moved before the background change' % n) if n else None


WAIT_A = {0x02, 0x07, 0x08, 0x09, 0x0A, 0x2D}   # the script waits for the player (Start and R work there)


def lock_spans(toks):
    """(lock, unlock, waits for the player between them) of each input lock
    (26 1 ... 26 0), with the waits before the lock"""
    spans, on, waits, before = [], None, 0, 0
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind != 'cmd':
            continue
        if op == 0x26 and a[:1] == (1,):
            if on is None:
                on, waits, at = pos, 0, before
        elif op == 0x26:
            if on is not None:
                spans.append((on, pos, waits, at))
            on = None
        elif op in WAIT_A:
            before += 1
            if on is not None:
                waits += 1
    return spans


def fix_card_locks(out, gtoks):
    """Start and R only work while the script waits for the player, so what
    an input lock does is which of those waits it covers. The Japanese game
    locks them over the location card at the start of a section. Where the
    DS's commands come in another order than the GBA's (the person shown after
    the card, not before it), the lock still came after the card, next to the
    unlock. Such a lock goes to the start of the section, where it covers the
    card again (only where the unlock comes after as many waits as in the
    Japanese script)."""
    out = list(out)
    f = list(range(len(out) + 1))
    js, ps = lock_spans(gtoks), lock_spans(out)
    if len(js) != len(ps) or not js:
        return out, f, None
    jon, joff, jw, jbefore = js[0]
    pon, poff, pw, pbefore = ps[0]
    items = parse(out, GBA_ARGS)[0]
    waits = [pos for pos, kind, op, a in items if kind == 'cmd' and op in WAIT_A and pos < poff]
    if jbefore or not jw or pw >= jw or len(waits) != jw:
        return out, f, None
    # the start of the section's first page: its first letter, or its wait
    ins = next(pos for pos, kind, op, a in items if kind == 'text' or pos == waits[0])
    if ins >= pon:
        return out, f, None
    out = out[:ins] + out[pon:pon + 2] + out[ins:pon] + out[pon + 2:]
    f = [x + 2 if ins <= x < pon else ins + (x - pon) if pon <= x < pon + 2 else x for x in f]
    return out, f, 'the lock over the location card moved back before it'


# The Japanese script always follows a fade to black (12, mode 2) with a wait
# by its speed (12 201: 0C 7, 12 202: 0C F, 12 204: 0C 19; 878 fades, no
# exception). Where the DS's commands and the GBA's were merged, that wait
# could end up elsewhere (before the fade, or after the next background):
# the new background or person then showed at once and the fade ran over
# them (Turnabout Sisters: Phoenix over the floor plans, then the fade to
# him; the court adjourned cutting to black). The wait goes back in.
FADE_OUT_WAITS = {1: 0x07, 2: 0x0F, 4: 0x19}


def fix_fade_waits(out):
    out = list(out)
    f = list(range(len(out) + 1))
    items = parse(out, GBA_ARGS)[0]
    n = 0
    for k in reversed(range(len(items))):
        pos, kind, op, a = items[k]
        if kind != 'cmd' or op != 0x12 or not a or a[0] >> 8 != 2 or not a[1] or (a[0] & 0xFF) not in FADE_OUT_WAITS:
            continue
        nxt = items[k + 1] if k + 1 < len(items) else None
        if nxt is not None and nxt[1] == 'cmd' and nxt[2] == 0x0C:
            continue
        p = pos + 4
        out = out[:p] + [0x0C, FADE_OUT_WAITS[a[0] & 0xFF]] + out[p:]
        f = [q + 2 if q >= p else q for q in f]
        n += 1
    return out, f, ('%d waits after fades to black put back' % n) if n else None


# Thoughts (blue text, 03 2) are not spoken: the person shown keeps their
# mouth shut through them. The engine runs the talking animation from the
# pose (1E) to the next wait for the player and again after each page break
# (02), whoever's text it is; the Japanese script gives thoughts a silent
# pose. The DS added thoughts after spoken lines on the same page ("Both
# witnesses are telling the truth. (For once...)"), and some continue past
# a page break with someone else shown talking (Gumshoe's mouth in Phoenix's
# "(Ugh. Not again.)"). There the mouth shuts as the thought starts: the
# wait before it becomes the DS's pause with the mouth closed (0C 8000|n,
# its 4E, which it uses for this in its later scripts), or one of a frame
# goes in. Where the Japanese section has such a thought itself, the
# section is left as it is (the original game's).
THOUGHT_COLOUR = 2


def thought_mouths(toks):
    """[('wait', position of a plain wait to close the mouth at) or
    ('insert', position for a mouth-closed wait)] for each thought typed while
    the person shown talks (after spoken text on the page, or on a page the
    talking went on to)"""
    res = []
    talking = shown = talks = spoken = page_cont = False
    colour, last_wait, blue_start = 0, None, None
    for pos, kind, op, a in parse(toks, GBA_ARGS)[0]:
        if kind == 'text':
            if colour == THOUGHT_COLOUR:
                if talking and (spoken or page_cont):
                    res.append(('wait', last_wait) if spoken and last_wait is not None else ('insert', blue_start))
                    talking = False
            else:
                spoken, last_wait = True, None
            continue
        if op == 0x03 and a:
            if a[0] == THOUGHT_COLOUR and colour != THOUGHT_COLOUR:
                blue_start = pos
            colour = a[0]
        elif op == 0x1E and a:
            shown, talks = bool(a[0] & 0xFF), a[1] != a[2]
            talking = shown and talks
            page_cont = False       # (a pose set for the page: the script's own)
        elif op == 0x31 and a and a[0] in (3, 4):
            shown = a[0] == 3       # (the person faded in or out)
            talking = talking and shown
        elif op == 0x0C and a:
            if a[0] & 0x8000:
                talking = False
            elif spoken:
                last_wait = pos
        elif op == 0x02:
            talking = shown and talks
            spoken, last_wait, page_cont, blue_start = False, None, True, pos + 1
        elif op in (0x2D, 0x2E, 0x07, 0x0A, 0x08, 0x09, 0x15, 0x0D):
            talking = spoken = page_cont = False
            last_wait = None
    return res


def fix_thought_mouths(out, gtoks):
    out = list(out)
    f = list(range(len(out) + 1))
    if thought_mouths(gtoks):
        return out, f, None
    n = 0
    for what, p in reversed(thought_mouths(out)):
        if what == 'wait':
            out[p + 1] |= 0x8000
        else:
            out = out[:p] + [0x0C, 0x8001] + out[p:]
            f = [q + 2 if q >= p else q for q in f]
        n += 1
    return out, f, ('%d thoughts with the mouth shut' % n) if n else None


PAN_WAIT = 0x23   # frames the GBA script waits after a court pan (1A)


def fix_pan_waits(out):
    """The DS waits 30 frames after a court pan before showing the person;
    the GBA pan runs a little longer and the GBA script always waits 35. A
    pose set while the pan is still running gets moved by its last steps,
    which left the person off-centre (up to 22 pixels) until the next pose
    change snapped them back."""
    out = list(out)
    items = parse(out, GBA_ARGS)[0]
    n = 0
    for k, (pos, kind, op, a) in enumerate(items):
        if kind == 'cmd' and op == 0x1A and k + 1 < len(items):
            p2, k2, op2, a2 = items[k + 1]
            if k2 == 'cmd' and op2 == 0x0C and a2[0] < PAN_WAIT:
                out[p2 + 1] = PAN_WAIT
                n += 1
    return out, n


TESTIMONY_EXTRA_WAIT = 6   # the DS's testimony start (28 1) holds its script 6 frames longer


def fix_testimony_waits(out):
    """The wait after the start of a testimony (28 1) is 6 frames longer, as
    the DS takes 6 frames more there before the first line (measured at
    every testimony)."""
    out = list(out)
    items = parse(out, GBA_ARGS)[0]
    n = 0
    for k, (pos, kind, op, a) in enumerate(items):
        if kind == 'cmd' and op == 0x28 and a and a[0] == 1 and k + 1 < len(items):
            p2, k2, op2, a2 = items[k + 1]
            if k2 == 'cmd' and op2 == 0x0C and not a2[0] & 0x8000:
                out[p2 + 1] = a2[0] + TESTIMONY_EXTRA_WAIT
                n += 1
    return out, n


# Animations the DS takes a frame to start: the DS holds its script one frame
# on the command that starts them (Redd White's sparkly hands, DS 15:a7 = GBA
# 0x1C58: measured at all 9 places it is shown, the text box comes back 129
# frames after the command on the DS and 127 here). The wait that follows the
# pose gets that frame.
START_HOLD = {(0x15, 0x1C58): 1}


def fix_start_holds(out):
    out = list(out)
    items = parse(out, GBA_ARGS)[0]
    n = 0
    for k, (pos, kind, op, a) in enumerate(items):
        if kind == 'cmd' and op == 0x1E and len(a) >= 2 and (a[0] & 0xFF, a[1]) in START_HOLD:
            for p2, k2, op2, a2 in items[k + 1:k + 4]:
                if k2 != 'cmd':
                    break
                if op2 == 0x0C and not a2[0] & 0x8000:
                    out[p2 + 1] = a2[0] + START_HOLD[(a[0] & 0xFF, a[1])]
                    n += 1
                    break
    return out, n


BOX_HOLDS = {0x02, 0x07, 0x08, 0x09, 0x0A, 0x0C, 0x0D, 0x15, 0x2D, 0x2E, 0x35, 0x36}


def fix_choice_order(out, dtoks, pairs):
    """A choice (08 / 09) whose answers the DS lists in another order than the
    Japanese script. The answer labels are the DS's, in the DS's order, and
    the jumps were the Japanese ones: in the chief's office (Turnabout
    Sisters, day 2) "File "J-S"" opened the T-Z file ("White"!) and "File
    "T-Z"" the J-S one. The jumps are put in the DS's order (the section the
    DS jumps to is the one paired with it), so each label leads to its own
    scene and the answers come in the DS's order. Section numbers only: no
    position in the section moves."""
    out = list(out)
    eo = [(p, op, a) for p, k, op, a in parse(out, GBA_ARGS)[0] if k == 'cmd' and op in (0x08, 0x09)]
    do = [(op, a) for p, k, op, a in parse(dtoks, DS_ARGS)[0] if k == 'cmd' and op in (0x08, 0x09)]
    n = 0
    if len(eo) != len(do):
        return out, n
    for (p, op, a), (dop, da) in zip(eo, do):
        k = 2 if op == 0x08 else 3
        if dop != op or len(da) < k:
            continue
        cur = list(a[:k])
        want = []
        for d in da[:k]:
            m = [g for g in cur if g >= 0x80 and pairs.get(g - 0x80) == d - 0x80]
            if len(m) != 1:
                break
            want.append(m[0])
        if len(want) == k and sorted(want) == sorted(cur) and want != cur:
            out[p + 1:p + 1 + k] = want
            n += 1
    return out, n


# The end of Turnabout Goodbyes' credits. The DS saves there (16: its game
# goes on to Rise from the Ashes) and goes to its title; the Japanese game
# fades the music out over the CAPCOM logo (22 7 FA), holds it, fades to black
# and goes to the title (49) without a save. The Japanese ending is put after
# the DS's 16: the main build passes over the 16 there (Command16, last
# chapter) and plays the Japanese ending; the Rise from the Ashes build saves
# at the 16 as the DS (its game goes on) and never gets to what follows.
def fix_credits_end(out, gt):
    out = list(out)
    f = list(range(len(out) + 1))
    gi = parse(gt, GBA_ARGS)[0]
    g49 = [k for k, x in enumerate(gi) if x[1] == 'cmd' and x[2] == 0x49]
    if len(g49) != 1:
        return out, f, None
    g22 = [k for k, x in enumerate(gi[:g49[0]]) if x[1] == 'cmd' and x[2] == 0x22]
    if not g22 or any(x[1] == 'text' for x in gi[g22[-1]:g49[0]]):
        return out, f, None
    tail = gt[gi[g22[-1]][0]:gi[g49[0]][0]]
    items = parse(out, GBA_ARGS)[0]
    o49 = [x[0] for x in items if x[1] == 'cmd' and x[2] == 0x49]
    o16 = [x[0] for x in items if x[1] == 'cmd' and x[2] == 0x16]
    if len(o49) != 1 or len(o16) != 1 or o16[0] > o49[0] \
            or any(x[1] == 'text' for x in items if o16[0] < x[0] < o49[0]):
        return out, f, None
    a, b = o16[0] + 1, o49[0]
    out = out[:a] + list(tail) + out[b:]
    d = len(tail) - (b - a)
    f = [q if q <= a else (a if q < b else q + d) for q in f]
    return out, f, 'the Japanese ending after the DS save (%d tokens)' % len(tail)


def fix_box_flash(out):
    """A text box shown (1C 0) and hidden again (1C 1) before any line, with
    a background change between them: the box came up for the one frame the
    new background is first shown with (the frame that ends a background
    change shows the registers as they were before its commands run).
    After Edgeworth's second Objection! when Dee Vasquez's first
    cross-examination runs dry the DS shows the box before cutting to
    Edgeworth; it stays hidden here, as in the Japanese game. Kept the same
    length: the 1C 0 becomes 1C 1."""
    out = list(out)
    items = parse(out, GBA_ARGS)[0]
    n = 0
    for k, (pos, kind, op, a) in enumerate(items):
        if not (kind == 'cmd' and op == 0x1C and a and a[0] == 0):
            continue
        bg = False
        for p2, k2, op2, a2 in items[k + 1:]:
            if k2 != 'cmd' or op2 in BOX_HOLDS:
                break
            if op2 == 0x1B:
                bg = True
            if op2 == 0x1C:
                if a2 and a2[0] == 1 and bg:
                    out[pos + 1] = 1
                    n += 1
                break
    return out, n


def map_pos(gpos_to_out, target):
    keys = sorted(gpos_to_out)
    for k in keys:
        if k >= target:
            return gpos_to_out[k]
    return gpos_to_out[keys[-1]] if keys else 0


def port(gfile, dfile, outfile, report=None, scenario_idx=None, pairs=None):
    global ANIM_MAP, ANIM_TAG, ANIM_ANY, ANIM_USUAL
    load_looks()
    global SCEN_IDX
    SCEN_IDX = scenario_idx
    mp = os.path.join(os.path.dirname(__file__), 'anim_map.json')
    ANIM_MAP = json.load(open(mp)) if os.path.exists(mp) else {}
    ANIM_TAG = os.path.basename(gfile).split('_script')[0]
    # a person's animations are the same in every chapter: what a DS pose
    # stands for elsewhere, and each person's most used GBA pose
    votes, usual = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    for k, gv in ANIM_MAP.items():
        tag, person, dv = k.split(':')
        votes[(int(person, 16), int(dv, 16))][gv] += 1
        usual[int(person, 16)][gv] += 1
    ANIM_ANY = {k: c.most_common(1)[0][0] for k, c in votes.items()}
    ANIM_USUAL = {k: c.most_common(1)[0][0] for k, c in usual.items()}
    global ANIM_VOTES, POSES_BG, GLASS
    gp = os.path.join(os.path.dirname(__file__), 'glass_poses.json')
    GLASS = {int(k, 16): set(int(v, 16) for v in vs)
             for k, vs in json.load(open(gp))['glass'].items()} if os.path.exists(gp) else {}
    global BOTTOMS
    bp = os.path.join(os.path.dirname(__file__), 'pose_bottoms.json')
    BOTTOMS = {(int(p, 16), int(a, 16)): v[1] for p, d in json.load(open(bp))['bottoms'].items()
               for a, v in d.items()} if os.path.exists(bp) else {}
    ANIM_VOTES = {k: set(c) for k, c in votes.items()}
    POSES_BG = {k: set(v for pr in c for v in pr) for k, c in seen_poses(os.path.dirname(gfile)).items()}
    global CHAPTER_POSES, CHAPTER_USUAL
    gb0, gn0, goffs0 = load(gfile)
    cp = collections.defaultdict(collections.Counter)
    for x in section_bounds(gb0, goffs0):
        if x:
            for pos, kind, op, a in parse(tokens(gb0, *x), GBA_ARGS)[0]:
                if kind == 'cmd' and op == 0x1E and a and a[0]:
                    cp[a[0]][a[1]] += 1
                    cp[a[0]][a[2]] += 1
    CHAPTER_POSES = {k: set(c) for k, c in cp.items()}
    CHAPTER_USUAL = {k: c.most_common(1)[0][0] for k, c in cp.items()}
    gb, gn, goffs = load(gfile)
    db, dn, doffs = load(dfile)
    G = section_bounds(gb, goffs)
    D = section_bounds(db, doffs)
    if pairs is None:
        pairs = pair_sections(gb, G, db, D)
    choices = {}
    cp = os.path.join(os.path.dirname(__file__), 'choice_table.json')
    if scenario_idx is not None and os.path.exists(cp):
        for c in json.load(open(cp)):
            if c['scenario'] == scenario_idx:
                choices[c['ds_section']] = c['ids']
    fp = os.path.join(os.path.dirname(__file__), 'gba_fixups.json')
    fixups = json.load(open(fp)).get(str(scenario_idx), {}) if scenario_idx is not None and os.path.exists(fp) else {}
    # A GBA section the DS split in two. Showing von Karma's letter to
    # Grossberg a second time (Turnabout Goodbyes' last day) jumps into
    # section B4, whose first half is his answer and ends with a jump back
    # (36); a second jump lands after it, on "Now, there's only one question
    # left." The DS made the first half a section of its own, so B4 paired
    # with the DS's second half only, the first half lost its English and
    # the jump back landed first: Grossberg said nothing the second time.
    # B4 is ported against the two DS sections joined (the first one's end,
    # 0D, and the second one's start, 00, are not in the GBA section).
    split = {}
    used_ds = set(v for v in pairs.values() if v is not None)
    for gi, di in pairs.items():
        if di is None or di < 1 or not G[gi] or not D[di] or not D[di - 1] or di - 1 in used_ds:
            continue
        git = parse(tokens(gb, *G[gi]), GBA_ARGS)[0]
        mid = [k for k, x in enumerate(git) if x[1] == 'cmd' and x[2] == 0x36
               and any(y[1] == 'text' for y in git[:k]) and any(y[1] == 'text' for y in git[k + 1:])]
        d1 = parse(tokens(db, *D[di - 1]), DS_ARGS)[0]
        d2 = parse(tokens(db, *D[di]), DS_ARGS)[0]
        c1 = [x[2] for x in d1 if x[1] == 'cmd']
        while c1 and c1[-1] == 0x00:
            c1.pop()
        if len(mid) == 1 and c1[-2:] == [0x36, 0x0D] and 0x35 not in c1 and any(x[1] == 'text' for x in d1) \
                and not any(x[1] == 'cmd' and x[2] in (0x35, 0x36) for x in d2):
            split[gi] = di - 1
    # find header entries used as jump descriptors
    desc_idx = set()
    for x in G:
        if not x:
            continue
        for pos, kind, op, args in parse(tokens(gb, *x), GBA_ARGS)[0]:
            if kind != 'cmd':
                continue
            if op == 0x35 and (args[0] & 0x80):
                desc_idx.add(args[1])
            if op == 0x36:
                desc_idx.add(args[0])
    sec_out = {}
    maps = {}
    dmaps = {}       # GBA section -> (DS token position -> output position)
    rec_pairs = {}   # GBA jump record -> the DS's
    lines = []
    carry = None    # who is shown at the end of the section before
    for gi, x in enumerate(G):
        if not x or gi in desc_idx:
            carry = None
            continue
        gt = tokens(gb, *x)
        if gi in pairs and D[pairs[gi]]:
            dt = apply_fixups(tokens(db, *D[pairs[gi]]), fixups.get(str(pairs[gi]), []))
            if gi in split:
                t1 = apply_fixups(tokens(db, *D[split[gi]]), fixups.get(str(split[gi]), []))
                t1 = t1[:max(p for p, k, op, a in parse(t1, DS_ARGS)[0] if k == 'cmd' and op == 0x0D)]
                d0 = 1 if dt and dt[0] == 0x00 else 0
                cut = len(t1) - d0
                dt = t1 + dt[d0:]
            out, m, patches, st, dm, rp = merge_section(gt, dt, choices.get(pairs[gi]))
            if gi in split:
                # (the jump records go by the positions in the DS section paired)
                dm = {p - cut: o for p, o in dm.items() if p >= len(t1)}
                st = dict(st, ds_joined='%x+%x' % (split[gi] + 0x80, pairs[gi] + 0x80))
            for r, dr in rp.items():
                rec_pairs.setdefault(r, set()).add(dr)
            out, f, note = fix_gavel(out, gt)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, gavel=note)
            out, f, note = fix_dark(out, gt)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, fade=note)
            out, f, note = fix_pairs(out, seen_pairs(os.path.dirname(gfile)))
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, pairs=note)
            out, f, note = fix_bg_order(out, gt)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, bg_order=note)
            out, f, note = fix_card_locks(out, gt)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, card_lock=note)
            out, f, note = fix_fade_waits(out)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, fade_waits=note)
            out, f, note = fix_thought_mouths(out, gt)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, thoughts=note)
            out, f, note = fix_credits_end(out, gt)
            m = {g: f[o] for g, o in m.items()}
            dm = {p: f[o] for p, o in dm.items()}
            patches = [(f[idx], tgt, dtg) for idx, tgt, dtg in patches]
            if note:
                st = dict(st, credits_end=note)
            out, note = fix_scene_poses(out, seen_poses(os.path.dirname(gfile)), glass_front(gt, dt), gt, m)
            if note:
                st = dict(st, poses=note)
            out, note = fix_moving_poses(out, os.path.dirname(gfile), carry)
            if note:
                st = dict(st, moving=note)
            out, n = fix_pan_waits(out)
            if n:
                st = dict(st, pan_waits=n)
            out, n = fix_testimony_waits(out)
            if n:
                st = dict(st, testimony_waits=n)
            out, n = fix_start_holds(out)
            if n:
                st = dict(st, start_holds=n)
            out, n = fix_box_flash(out)
            if n:
                st = dict(st, box_flash=n)
            out, n = fix_choice_order(out, dt, pairs)
            if n:
                st = dict(st, choice_order=n)
            nj = [0, 0]
            for idx, tgt, dtg in patches:
                if dtg is not None and dtg in dm:
                    out[idx] = dm[dtg] * 2      # where the DS's own jump lands
                    nj[0] += 1
                else:
                    out[idx] = map_pos(m, tgt) * 2
                    nj[1] += 1
            if patches:
                st = dict(st, jumps='%d as the DS, %d as the GBA' % tuple(nj))
            dmaps[gi] = dm
            lines.append('sec %3d <- ds %3d  %s' % (gi, pairs[gi], st))
        else:
            out = gt
            m = {p: p for p in range(len(gt))}
            lines.append('sec %3d   KEPT JAPANESE (no DS match)' % gi)
        sec_out[gi] = out
        maps[gi] = m
        carry = end_state(out)
    # assemble
    n = gn
    header = bytearray(struct.pack('<I', n) + b'\0' * (4 * n))
    body = bytearray()
    start = len(header)
    placed = {}
    newoffs = [0] * n
    for gi, x in enumerate(G):
        if gi in desc_idx:
            continue
        if not x:
            newoffs[gi] = goffs[gi]
            continue
        key = x[0]
        if key not in placed:
            placed[key] = start + len(body)
            body += struct.pack('<%dH' % len(sec_out[gi]), *sec_out[gi])
            if len(body) % 4:
                body += b'\0\0'
        newoffs[gi] = placed[key]
    # Jump records (where 35 / 36 go in another section). A record goes where
    # the DS's own record for the same jump lands, in the DS text: the GBA's
    # place, mapped through the commands the two scripts share, could fall
    # past the start of a conversation (which skipped its question and left
    # the answer pointer on an empty text box at Mia's files, and skipped
    # hiding Redd White on the detention center card after Bluecorp).
    njr = [0, 0]
    for idx in desc_idx:
        v = goffs[idx]
        off, sec = v & 0xFFFF, v >> 16
        newoff = None
        drs = rec_pairs.get(idx, set())
        if sec in dmaps and len(drs) == 1:
            dv = doffs[next(iter(drs))]
            dsec, doff = dv >> 16, (dv & 0xFFFF) // 2
            if pairs.get(sec) == dsec and doff in dmaps[sec]:
                newoff = dmaps[sec][doff] * 2
                njr[0] += 1
        if newoff is None:
            newoff = map_pos(maps.get(sec, {0: 0}), off // 2) * 2 if sec in maps else off
            njr[1] += 1
        newoffs[idx] = (sec << 16) | newoff
    jump_note = 'jump records: %d as the DS, %d as the GBA' % tuple(njr)
    struct.pack_into('<%dI' % n, header, 4, *newoffs)
    open(outfile, 'wb').write(bytes(header + body))
    if report:
        open(report, 'w').write('\n'.join(lines + [jump_note]) + '\n')
    kept = sum(1 for l in lines if 'KEPT' in l)
    return len(lines), kept


if __name__ == '__main__':
    total, kept = port(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
    print('%s: %d sections, %d left in Japanese' % (os.path.basename(sys.argv[3]), total, kept))
