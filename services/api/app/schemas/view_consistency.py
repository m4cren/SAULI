"""Small structured verdict for the two captured item views."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


Feature = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]


class ViewConsistency(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    verdict: Literal["same", "different", "uncertain", "no_item"]
    image_1_features: list[Feature] = Field(max_length=8)
    image_2_features: list[Feature] = Field(max_length=8)
    matching_features: list[Feature] = Field(max_length=8)
    conflicting_features: list[Feature] = Field(max_length=8)
    reason: str = Field(max_length=500)

    @property
    def is_reliably_same(self) -> bool:
        # Repeated perspectives can show one (or no separately listed)
        # distinctive match. Require visible observations of both items and
        # an affirmative verdict without concrete conflicting evidence.
        return (
            self.verdict == "same"
            and bool(self.image_1_features)
            and bool(self.image_2_features)
            and not self.conflicting_features
        )
