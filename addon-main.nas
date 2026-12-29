# addon-main.nas — Entrypoint for org.flightgear.addons.ai-atc

var ai_atc = {
    settings: nil,
    status: nil,

    testBridge: func() {
        var isConn = me.status.getNode("connected", 1).getValue();
        if (isConn) {
            setprop("/sim/messages/atc", "[AI ATC] Bridge OK — Python engine connected.");
        } else {
            setprop("/sim/messages/atc", "[AI ATC] Waiting for Python engine on UDP...");
        }
    }
};

globals["ai_atc"] = ai_atc;

var main = func(addon) {
    var baseNode = props.globals.getNode("/addons/by-id/" ~ addon.id, 1);
    ai_atc.settings = baseNode.getNode("settings", 1);
    ai_atc.status   = baseNode.getNode("status", 1);

    # Load AI traffic spawner/mover module and attach UDP listener
    io.load_nasal(addon.basePath ~ "/ai_traffic.nas", "ai_atc");
    ai_atc.init_ai_traffic(ai_atc.status);

    gui.Dialog.new(
        "/sim/gui/dialogs/ai-atc-settings/dialog",
        addon.basePath ~ "/gui/dialogs/ai-atc-settings.xml"
    );

    # Forward incoming ATC messages to on-screen subtitles when captions are enabled
    var lastMsgNode = ai_atc.status.getNode("last-atc-message", 1);
    setlistener(lastMsgNode, func(n) {
        var msg = n.getValue();
        if (msg != nil and msg != "" and ai_atc.settings.getValue("show-captions")) {
            setprop("/sim/messages/atc", msg);
        }
    }, 0, 0);

    # Track live connection state via heartbeat packets from Python
    var lastRxTime = 0;
    var hbNode = ai_atc.status.getNode("heartbeat", 1);
    setlistener(hbNode, func(n) {
        if ((n.getValue() or 0) > 0) {
            lastRxTime = systime();
            ai_atc.status.getNode("connected", 1).setBoolValue(1);
            ai_atc.status.getNode("status-text", 1).setValue("CONNECTED");
        }
    }, 0, 0);

    var watchdog = maketimer(1.5, func {
        if (lastRxTime > 0 and (systime() - lastRxTime) < 3.0) {
            ai_atc.status.getNode("connected", 1).setBoolValue(1);
            ai_atc.status.getNode("status-text", 1).setValue("CONNECTED");
        } else {
            ai_atc.status.getNode("connected", 1).setBoolValue(0);
            ai_atc.status.getNode("status-text", 1).setValue("DISCONNECTED (Start Python Engine)");
        }
    });
    watchdog.start();
};
