#!/bin/bash
# 怀旧服功夫派（Godot 4.6）：交给 TreeOS 会话启动器，等待会话结束后恢复 ES。
unit=treeos-kfp-godot.service
launcher=/usr/local/libexec/treeos-kfp/launch.py
[ -x "$launcher" ] || { echo "启动器缺失：$launcher"; sleep 3; exit 1; }
sudo -n "$launcher" --start || exit 1
for _ in $(seq 1 100); do
    systemctl is-active --quiet "$unit" && break
    sleep 0.2
done
systemctl is-active --quiet "$unit" || { echo "会话没有启动，返回 ES"; sleep 2; exit 1; }
while systemctl is-active --quiet "$unit"; do sleep 1; done
