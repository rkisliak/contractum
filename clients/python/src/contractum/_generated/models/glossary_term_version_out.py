from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast
from uuid import UUID
import datetime

if TYPE_CHECKING:
  from ..models.glossary_owner_out import GlossaryOwnerOut





T = TypeVar("T", bound="GlossaryTermVersionOut")



@_attrs_define
class GlossaryTermVersionOut:
    """ One term version. ``stable_url`` is set for released (approved or superseded) versions.

        Attributes:
            allowed_values (list[str]):
            change_type (str):
            classification (str):
            classification_lowered (bool):
            computed_change (str):
            content_sha256 (str):
            decided_at (datetime.datetime | None):
            decided_by (None | str):
            examples (list[str]):
            format_ (None | str):
            id (UUID):
            logical_type (str):
            major (int):
            meaning (str):
            minor (int):
            name (str):
            owner (GlossaryOwnerOut):
            pii (bool):
            proposed_at (datetime.datetime):
            proposed_by (str):
            reason_codes (list[str]):
            related_term_ids (list[UUID]):
            self_approved (bool):
            stable_url (None | str):
            state (str):
            synonyms (list[str]):
            term_id (UUID):
            term_state (str):
            unit (None | str):
            version (str):
     """

    allowed_values: list[str]
    change_type: str
    classification: str
    classification_lowered: bool
    computed_change: str
    content_sha256: str
    decided_at: datetime.datetime | None
    decided_by: None | str
    examples: list[str]
    format_: None | str
    id: UUID
    logical_type: str
    major: int
    meaning: str
    minor: int
    name: str
    owner: GlossaryOwnerOut
    pii: bool
    proposed_at: datetime.datetime
    proposed_by: str
    reason_codes: list[str]
    related_term_ids: list[UUID]
    self_approved: bool
    stable_url: None | str
    state: str
    synonyms: list[str]
    term_id: UUID
    term_state: str
    unit: None | str
    version: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.glossary_owner_out import GlossaryOwnerOut # noqa: PLC0415
        allowed_values = self.allowed_values



        change_type = self.change_type

        classification = self.classification

        classification_lowered = self.classification_lowered

        computed_change = self.computed_change

        content_sha256 = self.content_sha256

        decided_at: None | str
        if isinstance(self.decided_at, datetime.datetime):
            decided_at = self.decided_at.isoformat()
        else:
            decided_at = self.decided_at

        decided_by: None | str
        decided_by = self.decided_by

        examples = self.examples



        format_: None | str
        format_ = self.format_

        id = str(self.id)

        logical_type = self.logical_type

        major = self.major

        meaning = self.meaning

        minor = self.minor

        name = self.name

        owner = self.owner.to_dict()

        pii = self.pii

        proposed_at = self.proposed_at.isoformat()

        proposed_by = self.proposed_by

        reason_codes = self.reason_codes



        related_term_ids = []
        for related_term_ids_item_data in self.related_term_ids:
            related_term_ids_item = str(related_term_ids_item_data)
            related_term_ids.append(related_term_ids_item)



        self_approved = self.self_approved

        stable_url: None | str
        stable_url = self.stable_url

        state = self.state

        synonyms = self.synonyms



        term_id = str(self.term_id)

        term_state = self.term_state

        unit: None | str
        unit = self.unit

        version = self.version


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "allowed_values": allowed_values,
            "change_type": change_type,
            "classification": classification,
            "classification_lowered": classification_lowered,
            "computed_change": computed_change,
            "content_sha256": content_sha256,
            "decided_at": decided_at,
            "decided_by": decided_by,
            "examples": examples,
            "format": format_,
            "id": id,
            "logical_type": logical_type,
            "major": major,
            "meaning": meaning,
            "minor": minor,
            "name": name,
            "owner": owner,
            "pii": pii,
            "proposed_at": proposed_at,
            "proposed_by": proposed_by,
            "reason_codes": reason_codes,
            "related_term_ids": related_term_ids,
            "self_approved": self_approved,
            "stable_url": stable_url,
            "state": state,
            "synonyms": synonyms,
            "term_id": term_id,
            "term_state": term_state,
            "unit": unit,
            "version": version,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.glossary_owner_out import GlossaryOwnerOut # noqa: PLC0415
        d = dict(src_dict)
        allowed_values = cast(list[str], d.pop("allowed_values"))


        change_type = d.pop("change_type")

        classification = d.pop("classification")

        classification_lowered = d.pop("classification_lowered")

        computed_change = d.pop("computed_change")

        content_sha256 = d.pop("content_sha256")

        def _parse_decided_at(data: object) -> datetime.datetime | None:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                decided_at_type_0 = datetime.datetime.fromisoformat(data)



                return decided_at_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(datetime.datetime | None, data)

        decided_at = _parse_decided_at(d.pop("decided_at"))


        def _parse_decided_by(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        decided_by = _parse_decided_by(d.pop("decided_by"))


        examples = cast(list[str], d.pop("examples"))


        def _parse_format_(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        format_ = _parse_format_(d.pop("format"))


        id = UUID(d.pop("id"))




        logical_type = d.pop("logical_type")

        major = d.pop("major")

        meaning = d.pop("meaning")

        minor = d.pop("minor")

        name = d.pop("name")

        owner = GlossaryOwnerOut.from_dict(d.pop("owner"))




        pii = d.pop("pii")

        proposed_at = datetime.datetime.fromisoformat(d.pop("proposed_at"))




        proposed_by = d.pop("proposed_by")

        reason_codes = cast(list[str], d.pop("reason_codes"))


        related_term_ids = []
        _related_term_ids = d.pop("related_term_ids")
        for related_term_ids_item_data in (_related_term_ids):
            related_term_ids_item = UUID(related_term_ids_item_data)



            related_term_ids.append(related_term_ids_item)


        self_approved = d.pop("self_approved")

        def _parse_stable_url(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        stable_url = _parse_stable_url(d.pop("stable_url"))


        state = d.pop("state")

        synonyms = cast(list[str], d.pop("synonyms"))


        term_id = UUID(d.pop("term_id"))




        term_state = d.pop("term_state")

        def _parse_unit(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        unit = _parse_unit(d.pop("unit"))


        version = d.pop("version")

        glossary_term_version_out = cls(
            allowed_values=allowed_values,
            change_type=change_type,
            classification=classification,
            classification_lowered=classification_lowered,
            computed_change=computed_change,
            content_sha256=content_sha256,
            decided_at=decided_at,
            decided_by=decided_by,
            examples=examples,
            format_=format_,
            id=id,
            logical_type=logical_type,
            major=major,
            meaning=meaning,
            minor=minor,
            name=name,
            owner=owner,
            pii=pii,
            proposed_at=proposed_at,
            proposed_by=proposed_by,
            reason_codes=reason_codes,
            related_term_ids=related_term_ids,
            self_approved=self_approved,
            stable_url=stable_url,
            state=state,
            synonyms=synonyms,
            term_id=term_id,
            term_state=term_state,
            unit=unit,
            version=version,
        )


        glossary_term_version_out.additional_properties = d
        return glossary_term_version_out

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
