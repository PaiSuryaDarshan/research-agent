"""Case-sensitive unit whitelist and simple compound expressions."""

import re

UNITS = frozenset("""
1 % wt% at% mol% vol% ppm ppb
m cm mm µm μm um nm Å pm km
m² cm² mm²
kg g mg µg μg ug ng
s ms µs μs ns min h d
K °C °F mol mmol µmol μmol nmol
A mA µA μA C V mV Ω S mS µS μS F mF µF μF mAh Ah
Hz kHz MHz GHz N Pa kPa MPa GPa bar mbar atm Torr
J kJ MJ cal kcal eV meV W kW L mL µL μL M mM
Da u rad deg
""".split())
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
_FACTOR = re.compile(r"([^\s*/·^()]+)(?:\^([+-]?\d+))?")


def valid_unit(unit: str) -> bool:
    unit = unit.strip().replace("−", "-")
    if unit in UNITS:
        return True
    unit = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+", lambda match: "^" + match[0].translate(_SUPERSCRIPT), unit)
    unit = re.sub(r"\s*([*/·^])\s*", r"\1", unit)
    factors = re.split(r"[*/·\s]+", unit)
    # Preserve invalid repeated separators rather than treating them as whitespace.
    if re.search(r"[*/·]{2}", unit):
        return False
    return all((match := _FACTOR.fullmatch(factor)) is not None and match[1] in UNITS for factor in factors)
