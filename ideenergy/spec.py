# Copyright (C) 2021-2026 Luis López <luis@cuarentaydos.com>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301,
# USA.

"""Expected shape of the i-DE API responses, and how to check them.

This is the single source for the fields the library relies on. Only the fields
that are read are described, here or in the Home Assistant integration.
``ignored`` lists the other fields known to be sent, so that new ones stand out.
``docs/api.md`` explains the API in prose.

Pure functions: no I/O.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .endpoints import (
    _CONSUMPTION_IN_PROGRESS_ENDPOINT,
    _CONSUMPTION_PERIOD_ENDPOINT,
    _CONTRACT_DETAILS_ENDPOINT,
    _CONTRACT_SELECTION_ENDPOINT,
    _CONTRACTS_ENDPOINT,
    _GENERATION_PERIOD_ENDPOINT,
    _ICP_STATUS_ENDPOINT,
    _KEEP_SESSION,
    _LOGIN_ENDPOINT,
    _MEASURE_ENDPOINT,
    _POWER_DEMAND_LIMITS_ENDPOINT,
    _POWER_DEMAND_PERIOD_ENDPOINT,
    _TWO_FACTOR_CHECK_ENDPOINT,
)

NULL = type(None)
NUMBER = (int, float)


@dataclass(frozen=True)
class Obj:
    """A JSON object."""

    fields: Mapping[str, Any]
    optional: frozenset[str] = frozenset()
    ignored: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ListOf:
    """A JSON array whose items all have the same shape."""

    item: Any


# A shape is a Python type (str, int, float, bool, NULL), an Obj, a ListOf, or a
# tuple of them meaning "any of these"


@dataclass(frozen=True)
class EndpointSpec:
    name: str
    method: str
    url: str
    response: Any
    # HTTP statuses that are a known, valid answer, with the reason
    expected_failures: Mapping[int, str] = field(default_factory=dict)
    # Contacts the meter: slow, and can get the account blocked
    contacts_meter: bool = False

    def matches(self, method: str, url: str) -> bool:
        return (
            method == self.method and _url_pattern(self.url).fullmatch(url) is not None
        )


def _url_pattern(template: str) -> re.Pattern[str]:
    """A URL template from endpoints.py as a regex: each '{...}' matches anything."""
    parts = re.split(r"\{[^}]*\}", template)
    return re.compile("[^?#]+".join(re.escape(x) for x in parts))


def _names(*names: str) -> frozenset[str]:
    return frozenset(names)


SPECS: tuple[EndpointSpec, ...] = (
    EndpointSpec(
        "login",
        "POST",
        _LOGIN_ENDPOINT,
        # success: "true", with uCcr (the user token, may be empty), or
        # "userExpired" when two-factor authentication is required, with
        # message, userTfno and num (read) and sol (not read)
        Obj(
            {
                "success": str,
                "uCcr": str,
                "message": str,
                "userTfno": str,
                "num": str,
            },
            optional=_names("uCcr", "message", "userTfno", "num"),
            ignored=_names("redirect", "zona", "idioma", "sol"),
        ),
    ),
    EndpointSpec(
        "two-factor check",
        "POST",
        _TWO_FACTOR_CHECK_ENDPOINT,
        # numAccesos: also present on success, as "0". The answer to a wrong
        # code comes from the web code, not from a capture
        Obj(
            {"success": str, "numAccesos": str, "num": str},
            optional=_names("numAccesos", "num"),
        ),
    ),
    EndpointSpec(
        "keepalive",
        "POST",
        _KEEP_SESSION,
        # The client reads usSes and total.
        # A dead session is expected to answer {"usSes": ""}
        Obj(
            {"usSes": str, "total": str, "aviso": str},
            optional=_names("total", "aviso"),
        ),
    ),
    EndpointSpec(
        "contracts",
        "GET",
        _CONTRACTS_ENDPOINT,
        Obj(
            {
                "success": bool,
                "contratos": ListOf(
                    Obj(
                        # cups and direccion: read by the Home Assistant integration
                        {"codContrato": str, "cups": str, "direccion": str},
                        ignored=_names(
                            "tipo",
                            "tipUsoEnergiaCorto",
                            "tipUsoEnergiaLargo",
                            "estContrato",
                            "esTelegestionado",
                            "presion",
                            "fecUltActua",
                            "esTelemedido",
                            "tipSisLectura",
                            "estadoAlta",
                            "alias",
                        ),
                    )
                ),
            },
            ignored=_names("columnaAlias"),
        ),
    ),
    EndpointSpec(
        "contract selection",
        "GET",
        _CONTRACT_SELECTION_ENDPOINT + "{contract}",
        Obj({"success": bool}, ignored=_names("redirect")),
    ),
    EndpointSpec(
        "contract details",
        "GET",
        _CONTRACT_DETAILS_ENDPOINT,
        Obj(
            {
                "codContrato": NUMBER,
                # cups and listContador: read by the Home Assistant integration
                "cups": str,
                "listContador": ListOf(
                    Obj(
                        {"tipMarca": str},
                        ignored=_names(
                            "fecInstalEquipo",
                            "propiedadEquipo",
                            "tipAparato",
                            "numSerieEquipo",
                            "estadoTelemedida",
                            "direccionRegistrador",
                            "tfnoIP",
                            "dirPuntoMedida",
                            "claveLectura",
                            "numLineaRegistrador",
                            "tipEquipoRegistrador",
                            "fecFinVidaUtil",
                            "domicilioInstalador",
                        ),
                    )
                ),
            },
            ignored=_names(
                "ape1Titular",
                "ape2Titular",
                "codCliente",
                "codPoblacion",
                "codProvincia",
                "codPostal",
                "codSociedad",
                "codTarifaIblda",
                "codTension",
                "direccion",
                "dni",
                "emailFactElec",
                "esAutoconsumidor",
                "esAutogenerador",
                "esPeajeDirecto",
                "fecAltaContrato",
                "fecBajaContrato",
                "fecUltActua",
                "indEstadioPS",
                "indFraElectrn",
                "nomGestorOficina",
                "nomPoblacion",
                "nomProvincia",
                "nomTitular",
                "numCtaBancaria",
                "numTelefono",
                "numTelefonoAdicional",
                "potDia",
                "potMaxima",
                "presion",
                "puntoSuministro",
                "tipAparato",
                "tipCualificacion",
                "tipEstadoContrato",
                "tipo",
                "tipPuntoMedida",
                "tipSectorEne",
                "tipSisLectura",
                "tipSuministro",
                "tipUsoEnerg",
                "esTelegestionado",
                "esTelegestionadoFacturado",
                "esTelemedido",
                "cau",
                "esGranCuenta",
                "codPoliza",
                "direccionFiscal",
                "emailFactElec2",
                "emailFactElec3",
                "fecEnganchePoliza",
                "datosAutoconsumidorVO",
            ),
        ),
    ),
    EndpointSpec(
        "meter reading",
        "GET",
        _MEASURE_ENDPOINT,
        Obj(
            {"codSolicitudTGT": str, "valLecturaContador": str, "valMagnitud": str},
            ignored=_names("valInterruptor", "valEstado"),
        ),
        contacts_meter=True,
    ),
    EndpointSpec(
        "historical consumption",
        "GET",
        _CONSUMPTION_PERIOD_ENDPOINT,
        ListOf(
            Obj(
                {
                    "fechaDesde": str,
                    "periodos": ListOf(str),
                    "total": NUMBER,
                    "totalesPeriodosTarifarios": ListOf(NUMBER),
                    "valores": ListOf((*NUMBER, NULL)),
                    "valoresPeriodosTarifarios": ListOf(ListOf((*NUMBER, NULL))),
                },
                ignored=_names(
                    "cups",
                    "fechaHasta",
                    "maximo",
                    "posicionMaximo",
                    "periodoTarifarioMaximo",
                    "anomalias",
                ),
            )
        ),
    ),
    EndpointSpec(
        "historical generation",
        "GET",
        _GENERATION_PERIOD_ENDPOINT,
        Obj(
            {
                "fechaPeriodo": str,
                "y": Obj(
                    {
                        "data": ListOf(
                            ListOf(
                                (
                                    Obj(
                                        {"valor": str},
                                        ignored=_names("tipo", "excluido"),
                                    ),
                                    NULL,
                                )
                            )
                        )
                    },
                    ignored=_names(
                        "vars", "smps", "desc", "dataExcluido", "unidadesConsumo"
                    ),
                ),
            },
            ignored=_names(
                "periodoMuestra",
                "acumulado",
                "acumuladoCO2",
                "consumoMedio",
                "mostrarBotonComparar",
                "consumoMaximo",
                "posicionConsumoMaximo",
                "periodoConsumoMaximo",
                "mediaDiariaConsumo",
            ),
        ),
        expected_failures={403: "accounts without generation"},
    ),
    EndpointSpec(
        "consumption in progress",
        "GET",
        _CONSUMPTION_IN_PROGRESS_ENDPOINT,
        # Without data it answers {"mensaje": "No existen datos disponibles"}
        Obj(
            {"fechas": ListOf(str), "consumos": ListOf(NUMBER), "mensaje": str},
            optional=_names("fechas", "consumos", "mensaje"),
            ignored=_names("generacion"),
        ),
        # The library logs that it asks the meter; not verified
        contacts_meter=True,
    ),
    EndpointSpec(
        "power demand limits",
        "GET",
        _POWER_DEMAND_LIMITS_ENDPOINT,
        Obj(
            {"resultado": str, "fecMin": str, "fecMax": str},
            ignored=_names("resultadoMensaje"),
        ),
    ),
    EndpointSpec(
        "power demand",
        "GET",
        _POWER_DEMAND_PERIOD_ENDPOINT,
        Obj(
            {
                "potMaxMens": ListOf(
                    ListOf(Obj({"name": str, "y": NUMBER}, ignored=_names("x")))
                )
            },
            ignored=_names("potCont", "resultado", "resultadoMensaje"),
        ),
    ),
    EndpointSpec(
        "ICP status",
        "POST",
        _ICP_STATUS_ENDPOINT,
        Obj({"icp": str}),
        # Not known whether it asks the meter
        contacts_meter=True,
    ),
)


def find_spec(method: str, url: str) -> EndpointSpec | None:
    return next((x for x in SPECS if x.matches(method, url)), None)


@dataclass(frozen=True)
class Finding:
    """A difference between a response and its spec. Never holds values."""

    path: str
    kind: str  # "missing", "type" or "unknown"
    detail: str = ""


def _type_name(value: Any) -> str:
    return {NULL: "null", dict: "object", list: "array"}.get(
        type(value), type(value).__name__
    )


def _shape_name(shape: Any) -> str:
    if isinstance(shape, tuple):
        return " | ".join(_shape_name(x) for x in shape)
    if isinstance(shape, Obj):
        return "object"
    if isinstance(shape, ListOf):
        return "array"
    return "null" if shape is NULL else shape.__name__


def _is_instance(value: Any, shape: type) -> bool:
    # bool is an int in Python, but not in JSON
    if isinstance(value, bool):
        return shape is bool
    return isinstance(value, shape)


def _safe_key(key: str) -> str:
    # Keys are field names, but mask anything that looks like personal data
    return re.sub(r"\d{6,}", "<number>", key)


def validate(value: Any, shape: Any, path: str = "") -> list[Finding]:
    """Compare a decoded JSON value with a shape. Findings are deduplicated."""
    findings: dict[Finding, None] = {}
    _validate(value, shape, path or "$", findings)
    return list(findings)


def _validate(value: Any, shape: Any, path: str, out: dict[Finding, None]) -> None:
    if isinstance(shape, tuple):
        # Only one structured alternative is supported per union
        for alt in shape:
            if isinstance(alt, Obj) and isinstance(value, dict):
                return _validate(value, alt, path, out)
            if isinstance(alt, ListOf) and isinstance(value, list):
                return _validate(value, alt, path, out)
            if isinstance(alt, type) and _is_instance(value, alt):
                return None
        out[Finding(path, "type", f"{_shape_name(shape)}, got {_type_name(value)}")] = (
            None
        )
        return None

    if isinstance(shape, Obj):
        if not isinstance(value, dict):
            out[Finding(path, "type", f"object, got {_type_name(value)}")] = None
            return None
        for name, sub in shape.fields.items():
            if name in value:
                _validate(value[name], sub, f"{path}.{name}", out)
            elif name not in shape.optional:
                out[Finding(f"{path}.{name}", "missing")] = None
        for name in value:
            if name not in shape.fields and name not in shape.ignored:
                out[Finding(f"{path}.{_safe_key(name)}", "unknown")] = None
        return None

    if isinstance(shape, ListOf):
        if not isinstance(value, list):
            out[Finding(path, "type", f"array, got {_type_name(value)}")] = None
            return None
        for item in value:
            _validate(item, shape.item, f"{path}[]", out)
        return None

    if not _is_instance(value, shape):
        out[Finding(path, "type", f"{_shape_name(shape)}, got {_type_name(value)}")] = (
            None
        )
    return None
