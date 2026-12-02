"""The Intel Bluetooth cards this app may use, and picking the present one.

Only these USB IDs are ever opened or have their driver switched
(card_mode, driver_check, link), and only when exactly one of them is
present: a wrong device in Zadig or in a driver switch can disable, for
example, a keyboard. The list is the one Bumble's Intel driver accepts
(`bumble.drivers.intel.INTEL_USB_PRODUCTS`).

The AX211 is the card the app was developed and is used with every day.
The AX210 and BE200 are experimental: nobody has tried them with this app
yet (docs/FINDINGS.md, 2026-12-02).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable

INTEL_VID = 0x8087


@dataclasses.dataclass(frozen=True)
class CardModel:
    pid: int
    name: str
    tested: bool  # False: experimental, untested with this app

    @property
    def usb_id(self) -> str:
        """"8087:0033"."""
        return f"{INTEL_VID:04X}:{self.pid:04X}"

    @property
    def transport(self) -> str:
        """Bumble's transport name. Always by VID:PID, never by device index,
        so nothing else can be opened by mistake."""
        return f"usb:{self.usb_id}"

    @property
    def instance_prefix(self) -> str:
        """Start of the Windows device instance id of the card itself (not of
        an interface of a composite device, which adds `&MI_xx`)."""
        return f"USB\\VID_{INTEL_VID:04X}&PID_{self.pid:04X}\\"

    @property
    def label(self) -> str:
        """"Intel BE200 (USB 8087:0036, experimental, untested)"."""
        extra = "" if self.tested else ", experimental, untested"
        return f"{self.name} (USB {self.usb_id}{extra})"


AX211 = CardModel(0x0033, "Intel AX211", tested=True)
AX210 = CardModel(0x0032, "Intel AX210", tested=False)
BE200 = CardModel(0x0036, "Intel BE200", tested=False)
KNOWN = (AX211, AX210, BE200)
# Opened when Windows cannot be asked which card is present (as before the
# other cards were added).
DEFAULT = AX211


class CardError(Exception):
    pass


class NoCard(CardError):
    pass


class SeveralCards(CardError):
    pass


def model_for_instance_id(instance_id: str) -> CardModel | None:
    """The known card whose device instance id this is, else None."""
    upper = instance_id.upper()
    for model in KNOWN:
        if upper.startswith(model.instance_prefix):
            return model
    return None


def known_cards(instance_ids: Iterable[str]) -> list[tuple[str, CardModel]]:
    """(instance id, model) for each id that is one of the known cards."""
    found = []
    for instance_id in instance_ids:
        model = model_for_instance_id(instance_id)
        if model is not None:
            found.append((instance_id, model))
    return found


def one_card(instance_ids: Iterable[str]) -> tuple[str, CardModel]:
    """The only known card among the present devices' `instance_ids`.
    NoCard or SeveralCards otherwise: never guess between two."""
    found = known_cards(instance_ids)
    if not found:
        raise NoCard(f"no supported Intel Bluetooth card present ({supported_text()})")
    if len(found) > 1:
        names = ", ".join(model.label for _, model in found)
        raise SeveralCards(f"{len(found)} supported Intel Bluetooth cards present ({names}); "
                           "this app works only when exactly one is present")
    return found[0]


def supported_text() -> str:
    """"Intel AX211 (USB 8087:0033); experimental, untested: ..."."""
    tested = [m for m in KNOWN if m.tested]
    untested = [m for m in KNOWN if not m.tested]
    text = ", ".join(f"{m.name} (USB {m.usb_id})" for m in tested)
    if untested:
        text += "; experimental, untested: " + ", ".join(f"{m.name} (USB {m.usb_id})" for m in untested)
    return text
