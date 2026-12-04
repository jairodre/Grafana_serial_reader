# Examples

Ready-to-copy versions of `config/readers.yaml`. Nothing in this folder is
loaded by the system; it is only here to read and copy from.

To use one, copy it over your configuration, set `port:` for your device, and
apply it:

```bash
cp examples/current-sensor-tab-11-values.yaml config/readers.yaml
./dashboard.sh validate
./dashboard.sh selftest
./dashboard.sh resetscripts      # or ./dashboard.sh start
```

| File | What it shows |
|---|---|
| `complete-example.yaml` | The example explained in the main `README.md`: two serial devices and a Thorlabs power meter, a tab separator, several graphs with `title`, `plot: false`, `skip: true`, three dashboards (one arranged with `dashboards: layout:`), and a guard that switches a netBooter outlet off (`dry_run`; needs `./dashboard.sh secret PDU_PASSWORD`). Start here to learn the settings. |
| `readers.starter.yaml` | The default setup: one generic reader `device1` with four fields, disabled until you run `configure` or edit it. `freshinstall` resets `config/readers.yaml` to this file. |
| `rtd-8-values.yaml` | The RTD board: 8 comma-separated values (ADC count, ratio, resistance, temperatures, fault code) in one graph. |
| `current-sensor-tab-11-values.yaml` | One device, 11 tab-separated values grouped into three graphs with `title`; two unused columns ignored with `skip: true`. |
| `scale.yaml` | A 9600-baud scale, CSV files only, the raw value kept out of Grafana with `plot: false`, on its own `Scale` dashboard. |
| `two-devices-two-dashboards.yaml` | Two devices on two ports, each on its own Grafana dashboard via `dashboard:`. |
| `pm103-power-meter.yaml` | A Thorlabs PM103 power meter on USB (`pm1xx:` block): 10 Hz, 1470 nm, high bandwidth, power plotted and head temperature saved, on its own `Laser` dashboard, with a `_metadata.csv` next to each data file. |
| `dashboard-layout.yaml` | Panels placed by hand with `dashboards: <name>: layout:`: latest values in rows on top, graphs below, panels of a serial board and a power meter mixed in the same rows, on two dashboards. |
| `guards-and-actions.yaml` | Guards that switch a netBooter outlet off when a value stays too high (a CH552 total current and a power meter), with messages through a webhook, a warning-only guard, and `dry_run: true` for the first test. Needs `./dashboard.sh secret PDU_PASSWORD` and `secret NOTIFY_URL`. |
| `env.example` | What the private `.env` contains. Not copied: `./dashboard.sh init` creates `.env` with unique passwords. |

See the main `README.md` and `docs/IMPLEMENTATION_GUIDE.md` for every setting.
