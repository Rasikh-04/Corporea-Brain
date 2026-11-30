"""Which part of the brain each SynthSeg structure belongs to, for grouping the viewer's legend.

The groups follow the National Library of Medicine's MeSH anatomy tree (Medical Subject
Headings, A08.186.211 "Brain"), looked up on 2026-11-30 through the NLM's linked-data service
(``https://id.nlm.nih.gov/mesh/<descriptor>.json``). Each row records the MeSH descriptor and
tree number that place the structure in its group, so the grouping is a cited lookup, not
anatomy written from memory (rule 2). It is display organisation only: nothing is computed
from it.

Two judgement calls, both recorded rather than hidden:

- **Amygdala** sits under both Basal Ganglia (A08.186.211.200.885.287.249.152) and Limbic
  System (A08.186.211.180.090) in MeSH. It is listed with the hippocampus under Limbic system,
  the second of its two MeSH parents.
- **Cerebrospinal fluid** is a body fluid in MeSH (A12.207.270.210), not a brain structure.
  It is listed with the ventricles, which MeSH files under Cerebral Ventricles
  (A08.186.211.140), as "Ventricles and CSF".

A structure missing from this table lands in "Other structures", never dropped (rule 4), and
the table is keyed by FreeSurfer's structure name with the hemisphere prefix removed.
TODO(neuro-review): a clinician confirms the group names read naturally.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["RegionGroup", "REGION_GROUPS", "OTHER_GROUP", "group_for"]

_MESH_SOURCE: Final[str] = "MeSH (NLM), id.nlm.nih.gov, retrieved 2026-11-30"


@dataclass(frozen=True)
class RegionGroup:
    key: str
    name: str
    mesh_descriptor: str | None
    mesh_tree: str | None
    members: dict[str, str]  # FreeSurfer base name -> MeSH descriptor and tree that place it

    @property
    def source(self) -> str:
        if self.mesh_descriptor is None:
            return "No group in the cited table."
        return f"{_MESH_SOURCE}: {self.name} = {self.mesh_descriptor} ({self.mesh_tree})"


REGION_GROUPS: Final[tuple[RegionGroup, ...]] = (
    RegionGroup(
        "cerebrum",
        "Cerebrum",
        "D054022",
        "A08.186.211.200.885.287",
        {
            "Cerebral-Cortex": "Cerebral Cortex D002540, A08.186.211.200.885.287.500",
            "Cerebral-White-Matter": "White Matter D066127, A08.186.211.204; FreeSurfer "
            "names it cerebral",
        },
    ),
    RegionGroup(
        "cerebellum",
        "Cerebellum",
        "D002531",
        "A08.186.211.132.810.428.200",
        {
            "Cerebellum-Cortex": "Cerebellar Cortex D002525, A08.186.211.132.810.428.200.212",
            "Cerebellum-White-Matter": "FreeSurfer names it cerebellar white matter",
        },
    ),
    RegionGroup(
        "brain-stem",
        "Brain stem",
        "D001933",
        "A08.186.211.132",
        {"Brain-Stem": "Brain Stem D001933, A08.186.211.132"},
    ),
    RegionGroup(
        "diencephalon",
        "Diencephalon",
        "D004027",
        "A08.186.211.200.317",
        {
            "Thalamus": "Thalamus D013788, A08.186.211.200.317.826",
            "VentralDC": "FreeSurfer's name: ventral diencephalon",
        },
    ),
    RegionGroup(
        "basal-ganglia",
        "Basal ganglia",
        "D001479",
        "A08.186.211.200.885.287.249",
        {
            "Caudate": "Caudate Nucleus D002421, A08.186.211.200.885.287.249.487.550.184",
            "Putamen": "Putamen D011699, A08.186.211.200.885.287.249.487.550.784",
            "Pallidum": "Globus Pallidus D005917, A08.186.211.200.885.287.249.487.397",
            "Accumbens-area": "Nucleus Accumbens D009714, A08.186.211.200.885.287.249.487.775.500",
        },
    ),
    RegionGroup(
        "limbic",
        "Limbic system",
        "D008032",
        "A08.186.211.180",
        {
            "Hippocampus": "Hippocampus D006624, A08.186.211.180.405",
            "Amygdala": "Amygdala D000679, A08.186.211.180.090 (also under Basal Ganglia)",
        },
    ),
    RegionGroup(
        "ventricles",
        "Ventricles and CSF",
        "D002552",
        "A08.186.211.140",
        {
            "Lateral-Ventricle": "Lateral Ventricles D020547, A08.186.211.140.650",
            "Inf-Lat-Vent": "FreeSurfer's name: inferior horn of the lateral ventricle",
            "3rd-Ventricle": "Third Ventricle D020542, A08.186.211.140.840",
            "4th-Ventricle": "Fourth Ventricle D020546, A08.186.211.140.500",
            "CSF": "Cerebrospinal Fluid D002555, A12.207.270.210 (a body fluid in MeSH)",
        },
    ),
)

OTHER_GROUP: Final[RegionGroup] = RegionGroup("other", "Other structures", None, None, {})


def group_for(base_name: str) -> RegionGroup:
    """The group a FreeSurfer structure (hemisphere prefix removed) is listed under."""
    for group in REGION_GROUPS:
        if base_name in group.members:
            return group
    return OTHER_GROUP
