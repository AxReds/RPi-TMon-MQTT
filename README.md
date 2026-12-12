# RPi-TMon-MQTT v1.1.0

Raspberry-Pi Temperature Monitoring with MQTT integration (RPi-TMon-MQTT)
Copyright (C) 2022 Alessio Rossini alessior@live.com

This Python script reads the Raspberry Pi CPU temperature and publishes it to
an MQTT broker. Release v1.1.0 adopts Paho MQTT v2 and its version 2 callback API.
It publishes temperature only, not CPU utilization or RAM usage. Automatic
startup is not provided.

## Prerequisites

- A Raspberry Pi running a 64-bit OS that reports `aarch64` in `uname -m`.
  The code imports the temperature sensor only on this architecture; support
  for other platforms or architectures is not claimed.
- Access to the Raspberry Pi CPU temperature sensor through `gpiozero`.
- Python 3, pip, and the Python `venv` module. No specific Python version
  compatibility beyond this is claimed.
- Git to clone the repository.
- Network access to an MQTT broker, with its address, TCP port, credentials,
  and permission to publish to the chosen topic. The script uses a plain TCP
  MQTT connection; it does not configure TLS.
- An MQTT client for checking received messages, such as `mosquitto_sub`.

The pinned release dependencies in [requirements.txt](./requirements.txt) are:

- `paho-mqtt==2.1.0`
- `gpiozero==2.0.1`

## Installation

Run these commands on the Raspberry Pi host, starting from a clean clone:

```sh
git clone https://github.com/AxReds/RPi-TMon-MQTT.git
cd RPi-TMon-MQTT
git switch release/v1.1.0
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

If pip or `venv` is unavailable, install the corresponding Python tools using
your Raspberry Pi OS package manager before continuing.

## Configuration

Create `config.json` in the same directory as
[RPi-TMon-MQTT.py](./RPi-TMon-MQTT.py), regardless of the working directory
used to launch the script. This is a local file, is not included in the
repository, and is ignored by Git through the `/config.json` rule.
Never commit credentials.

Copy this valid JSON template and replace the string placeholders with your
own values. The numbers `1883` and `60` are example port and keepalive values;
adjust them for your broker, keeping them as JSON integers without quotes.

```json
{
  "username": "YOUR_MQTT_USERNAME",
  "password": "YOUR_MQTT_PASSWORD",
  "server": "YOUR_MQTT_BROKER_HOST",
  "port": 1883,
  "timeout": 60,
  "topic": "YOUR_MQTT_TOPIC"
}
```

- `username` and `password`: MQTT credentials, as strings.
- `server`: broker IP address or hostname, as a string.
- `port`: broker TCP port, as an integer.
- `timeout`: MQTT keepalive interval in seconds, as an integer; it is not
  the publishing interval or a connection timeout.
- `topic`: publication topic, as a string, for example `thereds-dev/CPU-Temp`.

Protect the configuration on the Raspberry Pi:

```sh
chmod 600 config.json
```

### First run without a configuration file

If `config.json` is missing, the script prompts to create a default file.
Answering `yes`, `y`, or simply pressing Enter creates a template beside the
script. Any other answer leaves it uncreated. The script then exits without
publishing; edit the file and run the script again.

The generated template contains placeholder strings for every field,
including `port` and `timeout`. Replace those two with JSON integers and fill
in the other settings before restarting. Apply `chmod 600 config.json` to
the generated file as well.

## Manual operation and verification

On the Raspberry Pi host, from the repository directory:

```sh
. .venv/bin/activate
python RPi-TMon-MQTT.py
```

The script reads and publishes the temperature every 2 seconds. Each payload
is a numeric scalar in degrees Celsius, for example `47.2`, not a JSON object
and not a value with a unit suffix. The destination is the configured `topic`.

To verify delivery, subscribe with an MQTT client using the same broker
settings and topic. For example, with `mosquitto_sub` installed separately:

```sh
mosquitto_sub -h YOUR_MQTT_BROKER_HOST -p 1883 \
  -u YOUR_MQTT_USERNAME -P YOUR_MQTT_PASSWORD \
  -t 'thereds-dev/CPU-Temp' -v
```

Replace the placeholders and example port, and use your actual configured
topic. Avoid putting real passwords in shell history or exposing them in
process arguments; use your client's protected credential configuration
where available.

Stop the script with **Ctrl+C**. Its broad exception handler may display a
generic broker error even during an intentional interruption.

## Troubleshooting

- **Configuration:** Ensure `config.json` is beside the script, readable by
  the account running it, and valid JSON with all six keys above. Keep
  `port` and `timeout` as integers. A missing or unreadable file can trigger
  the creation prompt; invalid JSON produces an invalid-data message.
- **Broker:** Check the hostname, network reachability, TCP port, credentials,
  and topic permissions. Use an MQTT subscriber to check the exact topic.
  Correct the settings and restart the script after a failure; the script
  does not implement its own retry loop for an initial connection failure.
- **Sensor:** Run on the Raspberry Pi host and confirm `uname -m` reports
  `aarch64`, the virtual environment has the pinned dependencies, and the
  CPU temperature sensor is accessible to the running account. A sensor or
  publishing error can also produce the generic broker error because the
  same exception handler covers connection, reading, and publishing.

## License

Copyright (C) 2022 Alessio Rossini alessior@live.com.
Distributed under the GNU General Public License, version 3 or later, as
stated in the script. See [LICENSE](./LICENSE).

