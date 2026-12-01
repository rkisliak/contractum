from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast
from uuid import UUID

if TYPE_CHECKING:
  from ..models.contract_meaning_out import ContractMeaningOut





T = TypeVar("T", bound="ContractVersionMeaningsOut")



@_attrs_define
class ContractVersionMeaningsOut:
    """ 
        Attributes:
            bindings (list[ContractMeaningOut]):
            contract_id (UUID):
            semver (str):
            version_id (UUID):
     """

    bindings: list[ContractMeaningOut]
    contract_id: UUID
    semver: str
    version_id: UUID
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.contract_meaning_out import ContractMeaningOut # noqa: PLC0415
        bindings = []
        for bindings_item_data in self.bindings:
            bindings_item = bindings_item_data.to_dict()
            bindings.append(bindings_item)



        contract_id = str(self.contract_id)

        semver = self.semver

        version_id = str(self.version_id)


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "bindings": bindings,
            "contract_id": contract_id,
            "semver": semver,
            "version_id": version_id,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.contract_meaning_out import ContractMeaningOut # noqa: PLC0415
        d = dict(src_dict)
        bindings = []
        _bindings = d.pop("bindings")
        for bindings_item_data in (_bindings):
            bindings_item = ContractMeaningOut.from_dict(bindings_item_data)



            bindings.append(bindings_item)


        contract_id = UUID(d.pop("contract_id"))




        semver = d.pop("semver")

        version_id = UUID(d.pop("version_id"))




        contract_version_meanings_out = cls(
            bindings=bindings,
            contract_id=contract_id,
            semver=semver,
            version_id=version_id,
        )


        contract_version_meanings_out.additional_properties = d
        return contract_version_meanings_out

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
