FROM alpine:3.22 AS bms-source
RUN apk add --no-cache git ca-certificates \
    && git init --quiet /tmp/bms \
    && git -C /tmp/bms fetch --quiet --depth=1 https://github.com/patman15/BMS_BLE-HA.git 2d2ca6a0857e7620b65f92c9d01976f8252c6cc7 \
    && git -C /tmp/bms checkout --quiet --detach FETCH_HEAD \
    && cp -a /tmp/bms/custom_components/bms_ble /bms_ble \
    && cp /tmp/bms/LICENSE /bms_ble/LICENSE

FROM python:3.12-alpine
RUN apk add --no-cache ca-certificates iproute2 \
    && apk add --no-cache --virtual .build-deps build-base libffi-dev python3-dev \
    && pip install --no-cache-dir websocket-client==1.8.0 tinytuya==1.21.1 paho-mqtt==2.1.0 PyYAML==6.0.2 bleak==1.1.1 \
    && apk del .build-deps
COPY activation_server.py /usr/local/bin/activation_server.py
COPY config.yaml /usr/local/bin/config.yaml
COPY tuya_discovery.py /usr/local/bin/tuya_discovery.py
COPY tuya_inventory.py /usr/local/bin/tuya_inventory.py
COPY hub_netbird.py hub_modules.py hub_mqtt.py hub_solar.py hub_dashboard.html /usr/local/bin/
COPY hub_tuya_cloud.py hub_homeassistant.py hub_eco_diagnostic.py hub_state_sync.py hub_can_watchdog.py hub_router_traffic.py hub_tablet.py hub_event_queue.py hub_bms.py /usr/local/bin/
COPY hub_automations.py hub_automations.yaml hub_bootstrap.py /usr/local/bin/
COPY ha_commands/ /usr/local/share/niu_ha_commands/
COPY eco_worthy_sensor.py eco_worthy_original.sha256 /usr/local/share/
COPY niu_can/ /usr/local/share/niu_can/
COPY tablet/ /usr/local/share/niu_tablet/
COPY --from=bms-source /bms_ble/ /usr/local/share/niu_bms_ble/
ADD --checksum=sha256:3204d51b4a2b21e740ea17fbdf38bc81cce6be95d866247cc4b31905cecaebf1 https://raw.githubusercontent.com/NemesisRE/kiosk-mode/62e96f7aebf7df17eddf8358d41d312ac0dfff5a50/dist/kiosk-mode.js /usr/local/share/niu_tablet/kiosk-mode.js
ADD --checksum=sha256:a36f43dd0cd9d652186535cfe6be5359d23b602adbaeaf483db22827113bacd9 https://raw.githubusercontent.com/NemesisRE/kiosk-mode/62e96f7aebf7df17eddf8358d41d312ac0dfff5a50/LICENSE /usr/local/share/niu_tablet/kiosk-mode.LICENSE
COPY logo.png /usr/local/bin/logo.png
COPY icon.png /usr/local/bin/icon.png
CMD ["python3", "/usr/local/bin/activation_server.py"]
