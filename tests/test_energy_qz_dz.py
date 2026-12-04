"""A route whose nodes each hold a DZ optimization with frequencies and a QZ single point at
that geometry (D305, EN-*, D56-D58): `get_energy_view` gives the relative energies at the
QZ//DZ level, and Claude finds that level by name (T-EN-64). Synthetic outputs only."""

import anyio
import httpx

from chembook3d.mcp_server import Bridge
from tests.test_mcp import ORIGIN, _json
from tests.test_node_merge import OPT_LEVEL, SP_LEVEL, water
from tests.test_pathway import edge

# node label: (DZ optimization energy, QZ single point energy), hartree
ENERGIES = {"A": (-76.4000, -76.5000), "B": (-76.4200, -76.5100), "C": (-76.4100, -76.5300)}


def test_relative_energies_at_qz_over_dz_through_the_mcp_tool(open_client):
    ids = {
        label: water(open_client, label, energy=dz, sp_energy=qz)
        for label, (dz, qz) in ENERGIES.items()
    }
    edge(open_client, ids["A"], ids["B"])
    edge(open_client, ids["B"], ids["C"])

    async def run():
        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=open_client.app), base_url=ORIGIN["Origin"]
        )
        bridge = Bridge(ORIGIN["Origin"], http=http)
        options = _json(await bridge.call("get_energy_options", {}))
        keys = {o["label"]: o["key"] for o in options["levels"]}
        assert SP_LEVEL in keys and OPT_LEVEL in keys  # both levels are offered, by name
        answers = {}
        for name, label in (("qz", SP_LEVEL), ("dz", OPT_LEVEL)):
            for kind in ("E", "G_qh"):
                args = {"level": keys[label], "type": kind, "reference": ids["A"]}
                answers[name, kind] = _json(await bridge.call("get_energy_view", args))
        return answers

    answers = anyio.run(run)
    reference = answers["qz", "G_qh"]["values"][ids["A"]]["value"]
    for label, (_, qz) in ENERGIES.items():
        node_id = ids[label]
        e_qz = answers["qz", "E"]["values"][node_id]["value"]
        assert abs(e_qz - qz) < 1e-9  # the single point's electronic energy
        correction = (
            answers["dz", "G_qh"]["values"][node_id]["value"]
            - answers["dz", "E"]["values"][node_id]["value"]
        )
        g_qz = answers["qz", "G_qh"]["values"][node_id]["value"]
        assert abs(g_qz - (qz + correction)) < 1e-9  # QZ energy with the DZ thermal correction
        relative = answers["qz", "G_qh"]["relative"][node_id]["value"]
        assert abs(relative - (g_qz - reference)) < 1e-9
