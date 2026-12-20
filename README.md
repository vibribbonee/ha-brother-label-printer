<img src="custom_components/brother_label_printer/brand/icon.png" alt="" width="64" height="64" align="right">

# Brother Network Label Printer

Prints labels from Home Assistant on a Brother network label printer: today's date for leftovers, pantry jars, storage bins.

[![Add to Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=vibribbonee&repository=ha-brother-label-printer&category=integration)

<img src="docs/labels.jpg" alt="A 62 mm QL label and a 12 mm P-touch tape" width="640">

## Printers

- **QL-710W**, with DK label rolls.
- **PT-E550W**, with P-touch tape.

## Setup

1. Install with the button above and restart Home Assistant.
2. **Settings → Devices & services → Add integration → Brother Network Label Printer.** Pick the model and enter its IP address.

An **Online** sensor shows whether the printer can be reached, and the printer is found again if its IP address changes.

## Print

```yaml
action: brother_label_printer.print_label
data:
  text: "Pea soup\n{{ now().strftime('%d %b').upper() }}"
  text_size: large
  alignment: center
```

Text, images and mixed blocks, copies, and the loaded tape or label size are in **Developer Tools → Actions**. With more than one printer, add `config_entry_id`.

## License

[MIT](LICENSE)
