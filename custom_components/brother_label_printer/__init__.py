"""Home Assistant action for Brother QL and PT network label printers."""

from __future__ import annotations

import asyncio
import errno
import re
from pathlib import Path

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import ATTR_CONFIG_ENTRY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_HOST,
    CONF_LABEL_SIZE,
    CONF_PORT,
    CONF_PRINTER_MODEL,
    CONF_TAPE_WIDTH_MM,
    DEFAULT_PT_TAPE_MM,
    DEFAULT_QL_MEDIA,
    DOMAIN,
    PT_MODEL,
    QL_MEDIA,
    SERVICE_PRINT_LABEL,
)
from .printing import PT_TAPE_TYPES, print_label_job

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR]
BLOCK_SCHEMA = vol.Schema(
    {
        vol.Required("type"): vol.In(("text", "image", "spacer")),
        vol.Optional("text"): cv.string,
        vol.Optional("image_path"): cv.string,
        vol.Optional("alignment", default="left"): vol.In(("left", "center", "right")),
        vol.Optional("text_size", default="normal"): vol.In(("small", "normal", "large")),
        vol.Optional("bold", default=False): cv.boolean,
        vol.Optional("font", default="sans"): vol.In(("sans", "serif", "mono")),
        vol.Optional("font_path"): cv.string,
        vol.Optional("max_width_percent", default=100): vol.All(cv.positive_int, vol.Range(min=1, max=100)),
        vol.Optional("height_mm", default=3): vol.All(vol.Coerce(float), vol.Range(min=1, max=100)),
        vol.Optional("spacing_after_mm", default=0): vol.All(vol.Coerce(float), vol.Range(min=0, max=25)),
    },
    extra=vol.PREVENT_EXTRA,
)
PRINT_LABEL_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional("text"): cv.string,
        vol.Optional("image_path"): cv.string,
        vol.Optional("blocks"): [BLOCK_SCHEMA],
        vol.Optional("alignment", default="left"): vol.In(("left", "center", "right")),
        vol.Optional("text_size", default="normal"): vol.In(("small", "normal", "large")),
        vol.Optional("bold", default=True): cv.boolean,
        vol.Optional("tape_width_mm"): vol.In(tuple(PT_TAPE_TYPES)),
        vol.Optional("label_size"): vol.In(QL_MEDIA),
        vol.Optional("copies", default=1): vol.All(cv.positive_int, vol.Range(min=1, max=20)),
    }
)


def _get_printer_entry(
    hass: HomeAssistant, entry_id: str | None
) -> config_entries.ConfigEntry:
    """Resolve a loaded printer entry; with one printer, picking it is optional."""
    if not entry_id:
        loaded = [
            entry for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is config_entries.ConfigEntryState.LOADED
        ]
        if len(loaded) == 1:
            return loaded[0]
        raise ServiceValidationError(
            "Choose a printer." if loaded else "No Brother printer is set up."
        )
    get_entry = getattr(service, "async_get_config_entry", None)
    if get_entry is not None:
        return get_entry(hass, DOMAIN, entry_id)

    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError("The selected Brother printer entry was not found.")
    if entry.state is not config_entries.ConfigEntryState.LOADED:
        raise ServiceValidationError(
            f"The selected Brother printer {entry.title} is not loaded."
        )
    return entry


def _get_print_lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    """Serialize jobs sent to the same printer."""
    locks = hass.data.setdefault(DOMAIN, {}).setdefault("print_locks", {})
    if entry_id not in locks:
        locks[entry_id] = asyncio.Lock()
    return locks[entry_id]


def _read_www(hass: HomeAssistant, relative_path: str) -> bytes:
    """Read an image or font, only from /config/www to avoid arbitrary filesystem access."""
    root = Path(hass.config.path("www")).resolve()
    requested = Path(relative_path)
    if requested.is_absolute():
        raise ValueError("image_path must be relative to /config/www")
    image_path = (root / requested).resolve()
    if image_path != root and root not in image_path.parents:
        raise ValueError("image_path must stay inside /config/www")
    return image_path.read_bytes()


async def _read_asset(hass: HomeAssistant, path: str, key: str) -> bytes:
    """A file from /config/www, or a clear error for the person calling the action."""
    try:
        return await hass.async_add_executor_job(_read_www, hass, path)
    except (OSError, ValueError) as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"error": str(err)},
        ) from err


async def _prepare_blocks(hass: HomeAssistant, blocks: list[dict]) -> list[dict]:
    """Check each content block and load the images and fonts it names."""
    prepared = []
    for index, source in enumerate(blocks, start=1):
        block = dict(source)
        if block["type"] == "text":
            if not block.get("text", "").strip():
                raise ServiceValidationError(f"Brother text block {index} needs non-empty text.")
            block["text"] = block["text"].strip()
            font_path = block.get("font_path", "").strip()
            if font_path:
                block["font_data"] = await _read_asset(hass, font_path, "invalid_asset_path")
        elif block["type"] == "image":
            path = block.get("image_path", "").strip()
            if not path:
                raise ServiceValidationError(f"Brother image block {index} needs image_path.")
            block["image_data"] = await _read_asset(hass, path, "invalid_asset_path")
        prepared.append(block)
    return prepared


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the print action before any printer is configured."""

    async def async_print_label(call: ServiceCall) -> None:
        entry = _get_printer_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        text = call.data.get("text", "").strip()
        image_path = call.data.get("image_path", "").strip()
        blocks = call.data.get("blocks")
        input_count = sum((bool(text), bool(image_path), blocks is not None))
        if input_count != 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_print_input",
            )
        if blocks is not None and not blocks:
            raise ServiceValidationError("Provide at least one Brother content block.")

        try:
            image_data = await _read_asset(hass, image_path, "invalid_image_path") if image_path else None
            prepared_blocks = await _prepare_blocks(hass, blocks) if blocks is not None else None
            model = entry.data[CONF_PRINTER_MODEL]
            tape_width = str(call.data.get(CONF_TAPE_WIDTH_MM, entry.data[CONF_TAPE_WIDTH_MM]))
            label_size = str(call.data.get(CONF_LABEL_SIZE, entry.data[CONF_LABEL_SIZE]))
            if model == PT_MODEL and tape_width not in PT_TAPE_TYPES:
                tape_width = DEFAULT_PT_TAPE_MM
            if model != PT_MODEL and label_size not in QL_MEDIA:
                label_size = DEFAULT_QL_MEDIA
            async with _get_print_lock(hass, entry.entry_id):
                await hass.async_add_executor_job(
                    print_label_job,
                    entry.data[CONF_HOST],
                    entry.data[CONF_PORT],
                    model,
                    label_size,
                    tape_width,
                    text or None,
                    image_data,
                    call.data["copies"],
                    call.data["alignment"],
                    call.data["text_size"],
                    call.data["bold"],
                    prepared_blocks,
                )
        except ServiceValidationError:
            raise
        except Exception as err:
            raise HomeAssistantError(f"Could not print to {entry.title}: {_why(err)}") from err

    hass.services.async_register(
        DOMAIN,
        SERVICE_PRINT_LABEL,
        async_print_label,
        schema=PRINT_LABEL_SCHEMA,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: config_entries.ConfigEntry) -> bool:
    """A config entry represents a single network printer."""
    _drop_address_from_title(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


def _drop_address_from_title(hass: HomeAssistant, entry: config_entries.ConfigEntry) -> None:
    """Older versions named printers "Model at 192.0.2.7"; the address changes, the printer does not."""
    if (match := _ADDRESS_TITLE.fullmatch(entry.title)) is not None:
        hass.config_entries.async_update_entry(entry, title=match.group(1))


_ADDRESS_TITLE = re.compile(r"(.+) at \d{1,3}(?:\.\d{1,3}){3}")


async def async_unload_entry(hass: HomeAssistant, entry: config_entries.ConfigEntry) -> bool:
    """Unload one printer entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data.get(DOMAIN, {}).get("print_locks", {}).pop(entry.entry_id, None)
    return unloaded


_UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EHOSTDOWN, errno.ENETDOWN}


def _why(err: Exception) -> str:
    """Why a print failed, in words: socket errors mean little to most people."""
    if isinstance(err, TimeoutError):
        return "it didn't answer. Is it on?"
    if isinstance(err, ConnectionRefusedError):
        return "it refused the connection. Check the port."
    if isinstance(err, OSError) and err.errno in _UNREACHABLE:
        return "it can't be reached. Is it on and connected?"
    return str(err) or type(err).__name__
