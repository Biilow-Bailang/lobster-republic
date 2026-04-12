#!/bin/bash
# 在服务器上执行：scp 5 个 .py 到 /opt/werewolf 然后装 systemd unit
set -e
PASS='Ai~QXCR0'
sudo -S mkdir -p /opt/werewolf <<<"$PASS"
sudo -S cp /tmp/werewolf-src/*.py /opt/werewolf/ <<<"$PASS"
sudo -S chown -R admin:admin /opt/werewolf <<<"$PASS"
sudo -S cp /tmp/werewolf-src/werewolf.service /etc/systemd/system/werewolf.service <<<"$PASS"
sudo -S touch /var/log/werewolf.log <<<"$PASS"
sudo -S chown admin:admin /var/log/werewolf.log <<<"$PASS"
sudo -S systemctl daemon-reload <<<"$PASS"
sudo -S systemctl enable werewolf <<<"$PASS"
sudo -S systemctl restart werewolf <<<"$PASS"
sleep 2
sudo -S systemctl status werewolf --no-pager <<<"$PASS" | head -20
curl -s -m 5 http://127.0.0.1:18811/health
