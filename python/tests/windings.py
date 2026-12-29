"""A transformer as what it is made of: coils on the three limbs of a core,
joined to stars and deltas. For checking what perunit makes of vector
groups, phase shifts and zero-sequence data; nothing here is taken from it,
and there is no sequence network in it.

Every limb ``p`` has one coil of every winding ``k``, with the rated voltage
``n_k``. In volts and amperes per turn:

- ``U_kp / n_k = E_p + sum over q of Z_k[p, q] n_k I_kq``: the voltage of a
  coil is that of its limb and what its leakage takes. ``Z_k`` is the same
  for every limb and between every two limbs, so that three equal currents
  see ``z0`` and three that add up to nothing see ``z1``;
- ``sum over k of n_k I_kp = (Y E)_p``: the ampere-turns of a limb balance,
  but for what magnetises the core.

A star joins one end of its coils, a delta each coil between two terminals.
The hours of a vector group come from which terminal the coil on a limb
belongs to and which way round it is.
"""

import numpy as np

A = np.exp(2j * np.pi / 3)


def _circulant(zero, other):
    """What is ``zero`` for three equal quantities and ``other`` for three
    that add up to nothing."""
    return np.full((3, 3), (zero - other) / 3.0) + other * np.eye(3)


def _coils(letter, turned, reversed_):
    """The voltages of the coils on the limbs a, b, c from those of the terminals."""
    m = np.zeros((3, 3))
    for limb in range(3):
        m[limb, (limb + turned) % 3] = 1.0
        if letter == "d":
            m[limb, (limb + turned + 1) % 3] = -1.0
    return -m if reversed_ else m


def _joined(letter, hours, reference):
    """The coils of a winding whose voltages lag those of the high-voltage
    winding, with the coils ``reference``, by ``hours`` times 30 degrees."""
    sequence = np.array([1.0, A**2, A])
    limb = np.angle((reference @ sequence)[0])
    found = []
    for turned in range(3):
        for reversed_ in (False, True):
            m = _coils(letter, turned, reversed_)
            angle = np.angle((m @ sequence)[0] * np.exp(-1j * np.pi / 6 * hours) * np.exp(-1j * limb))
            if abs(angle) < 1e-6:
                found.append(m)
    assert len(found) == 1, f"no {letter} winding turns by {hours} hours"
    return found[0]


class Winding:
    """One winding: ``letter`` ``"y"``, ``"yn"`` or ``"d"``; the hours by
    which it lags the first winding; its rated voltage in kV; its leakage
    impedances as a share of the rated voltage per MVA; the impedance in ohm
    between the neutral of a ``"yn"`` and earth, ``None`` if there is nothing;
    ``connected=False`` if its terminals are open."""

    def __init__(self, letter, hours, kv, z1, z0, neutral_ohm=0.0, connected=True):
        # what is between an isolated neutral and earth is None
        if letter == "yn" and neutral_ohm is None:
            letter, neutral_ohm = "y", 0.0
        self.letter, self.hours, self.z1, self.z0 = letter, hours, z1, z0
        self.neutral_ohm, self.connected = neutral_ohm, connected
        self.turns = kv if letter == "d" else kv / np.sqrt(3.0)


def line_currents(windings, voltages, y1=0.0, y0=0.0):
    """The currents in kA into the three terminals of every winding, from the
    voltages to earth in kV at them (anything where a winding is open)."""
    n = len(windings)
    # the coil currents of every winding, the limbs, the terminals of every
    # winding, and the neutrals
    size = 3 * n + 3 + 3 * n + n
    current = lambda k: slice(3 * k, 3 * k + 3)  # noqa: E731
    limb = slice(3 * n, 3 * n + 3)
    terminal = lambda k: slice(3 * n + 3 + 3 * k, 3 * n + 6 + 3 * k)  # noqa: E731
    neutral = lambda k: 6 * n + 3 + k  # noqa: E731
    rows, right = [], []

    def equations(count):
        block = np.zeros((count, size), dtype=complex)
        rows.append(block)
        right.append(np.zeros(count, dtype=complex))
        return block, right[-1]

    first = _coils(windings[0].letter[0], 0, False)
    joined = [first] + [_joined(w.letter[0], w.hours, first) for w in windings[1:]]
    for k, (w, m) in enumerate(zip(windings, joined)):
        # the coils of a star end at the neutral, on the side the winding begins at
        begins = m.sum(axis=1)
        block, _ = equations(3)
        block[:, terminal(k)] = m / w.turns
        block[:, neutral(k)] = -begins / w.turns
        block[:, limb] = -np.eye(3)
        # per MVA of three coils
        block[:, current(k)] = -_circulant(w.z0, w.z1) * 3.0 * w.turns
        block, known = equations(3)
        if w.connected:
            block[:, terminal(k)] = np.eye(3)
            known[:] = voltages[k]
        else:
            block[:, current(k)] = m.T
            if w.letter == "d":  # nothing holds the terminals of an open delta to earth
                block[2] = 0.0
                block[2, terminal(k)] = 1.0
        block, _ = equations(1)
        if w.letter == "y":  # nothing leaves an isolated neutral
            block[0, current(k)] = begins
        elif w.letter == "yn":
            block[0, neutral(k)] = 1.0
            block[0, current(k)] = -w.neutral_ohm * begins
        else:
            block[0, neutral(k)] = 1.0
    block, _ = equations(3)
    for k, w in enumerate(windings):
        block[:, current(k)] = w.turns * np.eye(3)
    # in A per turn at a voltage per turn of one, of three limbs
    block[:, limb] = -_circulant(y0, y1) / 3.0
    matrix, known = np.vstack(rows), np.concatenate(right)
    scale = np.abs(matrix).max(axis=1, keepdims=True)
    solution, *_, rank, _ = (*np.linalg.lstsq(matrix / scale, known / scale[:, 0], rcond=1e-13),)
    residual = np.abs(matrix @ solution - known) / scale[:, 0]
    assert residual.max() < 1e-9 * max(np.abs(solution).max(), 1.0), "the windings contradict each other"
    return [m.T @ solution[current(k)] for k, m in enumerate(joined)]


def star(sn_mva, vk_percent, vkr_percent, factors=(1.0, 1.0, 1.0)):
    """The impedances of three windings per MVA from the short-circuit
    voltages between high and medium, medium and low, high and low voltage,
    each measured at the smaller rated power of its pair."""
    pairs = ((0, 1), (1, 2), (0, 2))
    between = []
    for (a, b), vk, vkr, factor in zip(pairs, vk_percent, vkr_percent, factors):
        power = min(sn_mva[a], sn_mva[b])
        between.append(complex(vkr, np.sqrt(vk**2 - vkr**2)) / 100.0 / power * factor)
    hm, ml, hl = between
    return (hm + hl - ml) / 2, (hm + ml - hl) / 2, (ml + hl - hm) / 2


def neutrals(net, label):
    """What lies between the neutrals of a three-winding transformer and earth
    by the rows of ``net.earthing``, in ohm: high, medium, low voltage."""
    ohm = [0.0, 0.0, 0.0]
    if "earthing" in net:
        rows = net.earthing[(net.earthing.element_type == "trafo3w") & (net.earthing.element == label)]
        for k, side in enumerate(("hv", "mv", "lv")):
            here = rows[rows.side == side]
            closed = here[here.closed & here.in_service]
            if len(closed):
                ohm[k] = complex(closed.rn_ohm.iloc[0], closed.xn_ohm.iloc[0])
            elif len(here):
                ohm[k] = None
    return ohm


def group(text):
    """The windings of a vector group such as ``YN0yn0d11``, without the hours."""
    letters, k, low = [], 0, text.lower()
    while k < len(low):
        with_n = low[k + 1 : k + 2] == "n"
        letters.append(low[k] + "n" * with_n)
        k += 2 if with_n else 1
        while k < len(low) and low[k].isdigit():
            k += 1
    return letters
