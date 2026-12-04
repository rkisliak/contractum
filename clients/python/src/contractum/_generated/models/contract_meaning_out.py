from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast






T = TypeVar("T", bound="ContractMeaningOut")



@_attrs_define
class ContractMeaningOut:
    """ One binding of the version. ``recorded`` is true when ``version`` is the term version
    the binding resolved to at publish, false when it was resolved now. ``state`` is the term's
    state for the pinned major today. ``name``, ``meaning``, ``logical_type`` and
    ``classification`` are set only when you may read the term (``available``).

        Attributes:
            available (bool):
            binding_pointer (str):
            classification (None | str):
            column (None | str):
            logical_type (None | str):
            major (int):
            meaning (None | str):
            name (None | str):
            pointer (str):
            recorded (bool):
            state (str):
            term_id (str):
            version (None | str):
     """

    available: bool
    binding_pointer: str
    classification: None | str
    column: None | str
    logical_type: None | str
    major: int
    meaning: None | str
    name: None | str
    pointer: str
    recorded: bool
    state: str
    term_id: str
    version: None | str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        available = self.available

        binding_pointer = self.binding_pointer

        classification: None | str
        classification = self.classification

        column: None | str
        column = self.column

        logical_type: None | str
        logical_type = self.logical_type

        major = self.major

        meaning: None | str
        meaning = self.meaning

        name: None | str
        name = self.name

        pointer = self.pointer

        recorded = self.recorded

        state = self.state

        term_id = self.term_id

        version: None | str
        version = self.version


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "available": available,
            "binding_pointer": binding_pointer,
            "classification": classification,
            "column": column,
            "logical_type": logical_type,
            "major": major,
            "meaning": meaning,
            "name": name,
            "pointer": pointer,
            "recorded": recorded,
            "state": state,
            "term_id": term_id,
            "version": version,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        available = d.pop("available")

        binding_pointer = d.pop("binding_pointer")

        def _parse_classification(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        classification = _parse_classification(d.pop("classification"))


        def _parse_column(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        column = _parse_column(d.pop("column"))


        def _parse_logical_type(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        logical_type = _parse_logical_type(d.pop("logical_type"))


        major = d.pop("major")

        def _parse_meaning(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        meaning = _parse_meaning(d.pop("meaning"))


        def _parse_name(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        name = _parse_name(d.pop("name"))


        pointer = d.pop("pointer")

        recorded = d.pop("recorded")

        state = d.pop("state")

        term_id = d.pop("term_id")

        def _parse_version(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        version = _parse_version(d.pop("version"))


        contract_meaning_out = cls(
            available=available,
            binding_pointer=binding_pointer,
            classification=classification,
            column=column,
            logical_type=logical_type,
            major=major,
            meaning=meaning,
            name=name,
            pointer=pointer,
            recorded=recorded,
            state=state,
            term_id=term_id,
            version=version,
        )


        contract_meaning_out.additional_properties = d
        return contract_meaning_out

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
