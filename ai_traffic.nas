# ai_traffic.nas — Renders and smoothly interpolates 3D AI aircraft at display frame rate
# while receiving target states from Python UDP packets.

var simTimeDeltaSec = props.globals.getNode("sim/time/delta-sec", 1);

var ai_pool = {
    slots: {},
    loopRunning: 0,

    _nextFreeChild: func(rootNode, childName) {
        for (var i = 0; 1; i += 1) {
            var cn = rootNode.getChild(childName, i, 0);
            if (cn == nil) return rootNode.getChild(childName, i, 1);
            var idN = cn.getNode("id");
            if (idN == nil or idN.getValue() == nil) {
                return rootNode.getChild(childName, i, 1);
            }
        }
    },

    _nextFreeModelNode: func() {
        var modelsRoot = props.globals.getNode("models", 1);
        for (var i = 0; 1; i += 1) {
            if (modelsRoot.getChild("model", i, 0) == nil) {
                return modelsRoot.getChild("model", i, 1);
            }
        }
    },

    clockOffset: nil,   # sender time minus sim time
    interval: 0.1,      # measured seconds between packets
    lastPacket: nil,

    sync: func(t) {
        var off = t - getprop("/sim/time/elapsed-sec");
        if (me.clockOffset == nil or math.abs(off - me.clockOffset) > 1.0) me.clockOffset = off;
        else me.clockOffset += (off - me.clockOffset) * 0.02;
        if (me.lastPacket != nil and t > me.lastPacket and t - me.lastPacket < 1.5)
            me.interval += (t - me.lastPacket - me.interval) * 0.1;
        me.lastPacket = t;
    },

    spawnOrUpdate: func(slotId, callsign, modelPath, lat, lon, altFt, hdg, pitch, roll, kts, gnd, agl, gear, lights, flap) {
        var snap = {
            t: me.lastPacket, lat: num(lat), lon: num(lon), alt: num(altFt), hdg: num(hdg),
            pitch: num(pitch), roll: num(roll), kts: num(kts), gnd: (gnd == "1"), agl: num(agl),
            lights: lights, flap: num(flap),
        };
        var latNum = snap.lat;
        var lonNum = snap.lon;
        var altNum = snap.alt;
        var hdgNum = snap.hdg;
        var pitchNum = snap.pitch;
        var rollNum = snap.roll;
        var ktsNum = snap.kts;
        var gearFt = num(gear);
        var terrainM = geo.elevation(latNum, lonNum);
        if (terrainM != nil and snap.gnd) altNum = terrainM * M2FT + gearFt;

        var entry = me.slots[slotId];
        if (entry == nil) {
            var resolvedPath = modelPath;
            if (resolvepath(resolvedPath) == "") {
                resolvedPath = "Models/Geometry/glider.ac";
            }

            var aiRoot = props.globals.getNode("ai/models", 1);
            var aiNode = me._nextFreeChild(aiRoot, "aircraft");

            aiNode.getNode("id", 1).setIntValue(num(slotId));
            aiNode.getNode("callsign", 1).setValue(callsign ~ "");
            aiNode.getNode("valid", 1).setBoolValue(1);
            aiNode.getNode("radar/in-range", 1).setBoolValue(1);
            aiNode.getNode("controls/gear/gear-down", 1).setBoolValue(1);

            var latN   = aiNode.getNode("position/latitude-deg", 1);
            var lonN   = aiNode.getNode("position/longitude-deg", 1);
            var altN   = aiNode.getNode("position/altitude-ft", 1);
            var hdgN   = aiNode.getNode("orientation/true-heading-deg", 1);
            var pitchN = aiNode.getNode("orientation/pitch-deg", 1);
            var rollN  = aiNode.getNode("orientation/roll-deg", 1);
            var ktasN  = aiNode.getNode("velocities/true-airspeed-kt", 1);

            latN.setDoubleValue(latNum);
            lonN.setDoubleValue(lonNum);
            altN.setDoubleValue(altNum);
            hdgN.setDoubleValue(hdgNum);
            pitchN.setDoubleValue(pitchNum);
            rollN.setDoubleValue(rollNum);
            ktasN.setDoubleValue(ktsNum);

            var mNode = me._nextFreeModelNode();
            mNode.getNode("path", 1).setValue(resolvedPath);
            mNode.getNode("latitude-deg-prop", 1).setValue(latN.getPath());
            mNode.getNode("longitude-deg-prop", 1).setValue(lonN.getPath());
            mNode.getNode("elevation-ft-prop", 1).setValue(altN.getPath());
            mNode.getNode("heading-deg-prop", 1).setValue(hdgN.getPath());
            mNode.getNode("pitch-deg-prop", 1).setValue(pitchN.getPath());
            mNode.getNode("roll-deg-prop", 1).setValue(rollN.getPath());

            mNode.getNode("load", 1).remove();
            setprop("/ai/models/model-added", aiNode.getPath());

            entry = {
                ai: aiNode,
                model: mNode,
                latN: latN, lonN: lonN, altN: altN,
                hdgN: hdgN, pitchN: pitchN, rollN: rollN, ktasN: ktasN,
                buf: [snap], gearFt: gearFt, corr: nil, flap: snap.flap,
            };
            me.slots[slotId] = entry;
            me._ensureRenderLoop();
            return;
        }

        append(entry.buf, snap);
        if (size(entry.buf) > 40) entry.buf = subvec(entry.buf, size(entry.buf) - 40);
    },

    _renderFrame: func() {
        var ids = keys(me.slots);
        if (size(ids) == 0) {
            me.loopRunning = 0;
            return;
        }

        var dt = simTimeDeltaSec.getValue() or 0.016;
        if (dt > 0.25) dt = 0.25;

        # Show the world slightly in the past, so there is always a packet ahead to move towards.
        var delay = math.min(1.5, math.max(0.2, me.interval * 2.0));
        var play = getprop("/sim/time/elapsed-sec") + me.clockOffset - delay;

        foreach (var id; ids) {
            var e = me.slots[id];
            if (e == nil) continue;

            while (size(e.buf) > 2 and e.buf[1].t <= play) e.buf = subvec(e.buf, 1);
            var a = e.buf[0];
            var b = size(e.buf) > 1 ? e.buf[1] : a;
            var f = 0;
            if (b.t > a.t) f = math.max(0, math.min(1.2, (play - a.t) / (b.t - a.t)));

            var lat = a.lat + (b.lat - a.lat) * f;
            var lon = a.lon + (b.lon - a.lon) * f;
            var msl = a.alt + (b.alt - a.alt) * f;
            var agl = math.max(0, a.agl + (b.agl - a.agl) * f);
            var hdg = geo.normdeg(a.hdg + geo.normdeg180(b.hdg - a.hdg) * f);
            var pitch = a.pitch + (b.pitch - a.pitch) * f;
            var roll = a.roll + (b.roll - a.roll) * f;
            var onGround = (agl <= 0.05);

            # Python's height is measured from the airfield. Correct it to the scenery only on or just
            # above the runway: following the terrain further out makes aircraft jump at shorelines.
            var field = msl - (a.agl + (b.agl - a.agl) * f);
            var tM = geo.elevation(lat, lon);
            if (tM != nil) {
                var w = math.max(0, math.min(1.0, (60.0 - agl) / 50.0));
                if (w > 0) {
                    var target = (tM * M2FT - field) * w;
                    if (e.corr == nil) e.corr = target;
                    e.corr += (target - e.corr) * math.min(1.0, dt * 6.0);
                } elsif (e.corr != nil) {
                    e.corr -= e.corr * math.min(1.0, dt / 10.0);     # fade out gently after takeoff
                }
            }
            var drawAlt = msl + e.gearFt + (e.corr == nil ? 0 : e.corr);

            var descending = b.agl < a.agl;
            e.ai.getNode("controls/gear/gear-down", 1).setBoolValue(onGround or agl < 250.0 or (descending and agl < 2000.0));

            # models that have no such light or flap simply ignore these
            foreach (var l; [["b", "beacon"], ["n", "nav-lights"], ["t", "taxi-light"],
                             ["s", "strobe"], ["l", "landing-lights"]]) {
                e.ai.getNode("controls/lighting/" ~ l[1], 1).setBoolValue(find(l[0], b.lights) >= 0);
            }
            e.flap += math.max(-dt / 8.0, math.min(dt / 8.0, b.flap - e.flap));   # flaps take time
            e.ai.getNode("surface-positions/flap-pos-norm", 1).setDoubleValue(e.flap);

            e.latN.setDoubleValue(lat);
            e.lonN.setDoubleValue(lon);
            e.altN.setDoubleValue(drawAlt);
            e.hdgN.setDoubleValue(hdg);
            e.pitchN.setDoubleValue(pitch);
            e.rollN.setDoubleValue(roll);
            e.ktasN.setDoubleValue(b.kts);
        }

        settimer(func me._renderFrame(), 0);
    },

    _ensureRenderLoop: func() {
        if (!me.loopRunning) {
            me.loopRunning = 1;
            settimer(func me._renderFrame(), 0);
        }
    },

    despawn: func(slotId) {
        var entry = me.slots[slotId];
        if (entry != nil) {
            if (entry.model != nil) entry.model.remove();
            if (entry.ai != nil) {
                entry.ai.getNode("valid", 1).setBoolValue(0);
                var idN = entry.ai.getChild("id");
                if (idN != nil) idN.remove();
                entry.ai.remove();
            }
            delete(me.slots, slotId);
        }
    },

    purgeBuiltInTraffic: func() {
        setprop("/sim/traffic-manager/enabled", 0);
        foreach (var id; keys(me.slots)) me.despawn(id);
        me.clockOffset = nil;
        me.lastPacket = nil;
        var aiRoot = props.globals.getNode("ai/models");
        if (aiRoot == nil) return;
        foreach (var child; aiRoot.getChildren("aircraft")) {
            var idNode = child.getNode("id");
            var idStr = idNode != nil ? "" ~ idNode.getValue() : "";
            if (!contains(me.slots, idStr)) {
                child.getNode("valid", 1).setBoolValue(0);
                child.remove();
            }
        }
    },

    handlePacket: func(raw) {
        if (raw == nil or raw == "") return;
        var cmds = split(";", raw);
        foreach (var cmd; cmds) {
            var f = split(":", cmd);
            if (size(f) >= 2 and f[0] == "T") {
                me.sync(num(f[1]));
            } elsif (size(f) >= 16 and f[0] == "UPD" and me.clockOffset != nil) {
                me.spawnOrUpdate(f[1], f[2], f[3], f[4], f[5], f[6], f[7], f[8], f[9], f[10], f[11], f[12], f[13], f[14], f[15]);
            } elsif (size(f) >= 2 and f[0] == "DEL") {
                me.despawn(f[1]);
            } elsif (size(f) >= 1 and f[0] == "PURGE") {
                me.purgeBuiltInTraffic();
            }
        }
    }
};

var init_ai_traffic = func(statusNode) {
    var cmdNode = statusNode.getNode("ai-command", 1);
    setlistener(cmdNode, func(n) {
        ai_pool.handlePacket(n.getValue());
    }, 0, 0);
};
