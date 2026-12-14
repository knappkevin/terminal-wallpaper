import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import QtQuick
import QtQuick.Shapes
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Terminal Wallpaper: a real VTE terminal (via term-bg.py) rendered on the
// BOTTOM layer above whatever wallpaper the stock omarchy.background plugin
// provides. The stock plugin owns the Background layer and the "background"
// IPC target; we just listen for Color singleton changes (same event the
// shell's UI reacts to) and nudge the helper via SIGHUP. Double-click on the
// desktop opens our config menu; right-click opens the stock wallpaper picker.
Item {
  id: root

  // Injected by the shell host.
  property string omarchyPath: Quickshell.env("OMARCHY_PATH")
  property var shell: null
  property var manifest: null
  property var pluginRegistry: null

  readonly property string home: Quickshell.env("HOME")
  readonly property string stateHome: home + "/.local/state"
  readonly property string pluginId: manifest && manifest.id ? String(manifest.id) : "knappkevin.terminal-wallpaper"
  readonly property string pluginDir: manifest && manifest.__sourceDir ? String(manifest.__sourceDir) : (home + "/.config/omarchy/plugins/" + pluginId)
  readonly property string helperPath: pluginDir + "/term-bg.py"
  readonly property string settingsPath: stateHome + "/omarchy/terminal-wallpaper/terminal-wallpaper.json"

  // --------------------------------------------------- desktop double-click
  // Transparent per-screen surface on the Background layer. The stock
  // omarchy.background plugin renders the actual wallpaper image; we only
  // need this for the MouseArea that catches double-clicks on desktop areas
  // not covered by the terminal overlay.
  Variants {
    model: Quickshell.screens

    PanelWindow {
      id: panel
      required property var modelData

      screen: modelData
      anchors { top: true; bottom: true; left: true; right: true }

      color: "transparent"
      updatesEnabled: true

      WlrLayershell.namespace: "omarchy-terminal-wallpaper"
      WlrLayershell.layer: WlrLayer.Background
      WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
      exclusionMode: ExclusionMode.Ignore

      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onDoubleClicked: function(mouse) {
          if (mouse.button === Qt.RightButton) {
            if (!bgSwitchProc.running) bgSwitchProc.running = true
          } else {
            root.openMenu()
          }
          mouse.accepted = true
        }
      }
    }
  }

  // ------------------------------------------------------------ settings
  readonly property string screensaverCommand: "while true; do ttfx -i ~/.config/omarchy/branding/screensaver.txt --frame-rate 40 --canvas-width 0 --canvas-height 0 --reuse-canvas --anchor-canvas c --anchor-text c --random-effect --no-eol --no-restore-cursor; done"

  // One entry per terminal on the desktop; later entries draw on top.
  // `runId` only ever increases: a bump tells the helper to run that
  // terminal's command again.
  readonly property var terminalDefaults: ({
    // Fresh installs and new terminals start on fastfetch; the screensaver
    // loop stays available as a quick pick.
    command: "fastfetch",
    // Large: centred with a margin, so a fresh install shows a frame with
    // corners to grab instead of a wall-to-wall terminal.
    posX: 10, posY: 10, sizeX: 80, sizeY: 80,
    fontSize: 13,
    bgOpacity: 0.0,
    interactive: false,
    runId: 0
  })
  readonly property var terminalKeys: Object.keys(terminalDefaults)

  // A terminal added with +: Small, so it doesn't hide the first.
  readonly property var newTerminalDefaults: ({
    command: "fastfetch",
    posX: 25, posY: 25, sizeX: 50, sizeY: 50
  })

  // Shared by every terminal. fontFamily, the colours, autoRestart and
  // cursorVisible are file-only settings.
  readonly property var defaults: ({
    fontFamily: "monospace",
    fgColor: "#dddddd",
    bgColor: "#111111",
    autoRestart: false,
    cursorVisible: false,
    useTheme: true,
    debug: false,
    // `bin` names the program when the command doesn't start with it;
    // `install` is shown when it's missing (nothing Omarchy ships needs one).
    quickPicks: [
      { label: "Screensaver", command: screensaverCommand, bin: "ttfx" },
      { label: "fastfetch", command: "fastfetch" },
      { label: "btop", command: "btop" },
      // Conway's Life in two theme colours: a newborn joins the team most of
      // its three parents are on. gawk ships with Arch's base, so nothing to
      // install. S: seconds per generation, Q: still frames before a fresh
      // start, GEN: generations before one anyway. C1/C2: theme palette slots
      // 0-7. Default 2/4 (green/blue): of the 25 installed themes only one
      // paints either slot red, and they are the furthest apart of any pair in
      // the worst theme. Slot 1 is red itself and slot 5 is often red too
      // (Matte Black: magenta = #D35F5F = its red).
      { label: "Life", command: `gawk -v S=0.14 -v Q=15 -v GEN=3000 -v C1=2 -v C2=4 -v C=$(tput cols) -v L=$(tput lines) '@load "time";function s(  y,k,j,v,c){for(y=0;y<H;y++)for(k=0;k<K;k++){v=0;c=0;for(j=0;j<WK[k];j++)if(rand()<.3){v+=2^j;if(rand()<.5)c+=2^j}G[y,k]=v;D[y,k]=c}q=0;n=0}function sh(A,P1,P2,  y,k,c){for(y=0;y<H;y++)for(k=0;k<K;k++){c=A[y,k];P1[y,k]=and(or(lshift(c,1),and(rshift(A[y,P[k]],WK[P[k]]-1),1)),M[k]);P2[y,k]=or(rshift(c,1),lshift(and(A[y,N[k]],1),WK[k]-1))}}function ad(a1,a2,a3,b1,b2,c1,c2,c3,  x,s1,s2,s3,k1,k2,k3,k4,t1){x=xor(a1,a2);s1=xor(x,a3);k1=or(and(a1,a2),and(a3,x));x=xor(b1,b2);s2=xor(x,c1);k2=or(and(b1,b2),and(c1,x));s3=xor(c2,c3);k3=and(c2,c3);x=xor(s1,s2);S0=xor(x,s3);k4=or(and(s1,s2),and(s3,x));x=xor(k1,k2);t1=xor(x,k3);F4=or(or(and(k1,k2),and(k3,x)),and(t1,k4));S1=xor(t1,k4)}function fg(c){if(c==lf)return "";lf=c;return E "[3" c "m"}BEGIN{E=sprintf("%c",27);B=48;W=C-C%2;H=L*2;K=int((W+B-1)/B);for(k=0;k<K;k++){WK[k]=k<K-1?B:W-(K-1)*B;M[k]=2^WK[k]-1;P[k]=(k+K-1)%K;N[k]=(k+1)%K}for(i=0;i<256;i++){z="";lf=-1;for(j=0;j<2;j++){ta=and(rshift(i,j),1);tt=and(rshift(i,j+2),1);ba=and(rshift(i,j+4),1);bt=and(rshift(i,j+6),1);ct=tt?C2:C1;cb=bt?C2:C1;if(!ta&&!ba)z=z " ";else if(!ba)z=z fg(ct) "▀";else if(!ta)z=z fg(cb) "▄";else if(ct==cb)z=z fg(ct) "█";else{z=z E "[3" ct ";4" cb "m▀" E "[49m";lf=ct}}R[i]=z}srand();s();printf "%s",E "[?25l" E "[2J";for(;;){a=gettimeofday();o="";for(r=0;r<L;r++)for(k=0;k<K;k++){t=G[2*r,k];b=G[2*r+1,k];tc=D[2*r,k];bc=D[2*r+1,k];if(t==DT[r,k]&&b==DB[r,k]&&tc==DU[r,k]&&bc==DV[r,k])continue;DT[r,k]=t;DB[r,k]=b;DU[r,k]=tc;DV[r,k]=bc;o=o E "[" (r+1) ";" (k*B+1) "H";for(i=0;i<WK[k];i+=2)o=o R[and(rshift(t,i),3)+4*and(rshift(tc,i),3)+16*and(rshift(b,i),3)+64*and(rshift(bc,i),3)]}printf "%s",o;fflush();sh(G,EW,EE);sh(D,UW,UE);d=0;for(y=0;y<H;y++){u=y?y-1:H-1;w=y<H-1?y+1:0;for(k=0;k<K;k++){ad(EW[u,k],G[u,k],EE[u,k],EW[y,k],EE[y,k],EW[w,k],G[w,k],EE[w,k]);v=G[y,k];h=and(and(S1,xor(F4,M[k])),or(S0,v));ad(UW[u,k],D[u,k],UE[u,k],UW[y,k],UE[y,k],UW[w,k],D[w,k],UE[w,k]);Z[y,k]=h;Y[y,k]=or(and(D[y,k],h),and(and(h,xor(v,M[k])),S1));d+=h!=v}}for(y=0;y<H;y++)for(k=0;k<K;k++){G[y,k]=Z[y,k];D[y,k]=Y[y,k]}q=d<H*K/20?q+1:0;if(q>Q||++n>GEN)s();z=S-(gettimeofday()-a);if(z>0)sleep(z)}}'` },
      // Rainbow (the theme palette, cycled per column, which is the closest
      // stock cmatrix gets to a gradient), bold, asynchronous, characters
      // changing as they fall, stepping half as fast as the default.
      { label: "cmatrix", command: "cmatrix -abk -u 2", install: "omarchy pkg aur add cmatrix-git" },
      { label: "donut", command: "donut", install: "omarchy pkg aur add donut.c" },
      // cava draws in the terminal's default colour, which follows the theme.
      { label: "cava", command: "cava", install: "omarchy pkg add cava" }
    ],
    // Freeze the command while windows, the lock screen or a sleeping
    // display hide it.
    pauseWhenCovered: true,
    terminals: [terminalDefaults]
  })

  property var cfg: ({})

  function setting(key) {
    var v = cfg[key]
    if (v === undefined || v === null) return defaults[key]
    return v
  }

  // Only known keys are written back, so settings a newer version dropped
  // (and a pre-1.1 file's top-level terminal keys) leave the file.
  function mergedConfig() {
    var out = {}
    for (var k in defaults) out[k] = setting(k)
    return out
  }

  // False when the text isn't a JSON object; the last good settings stay.
  function parseSettings(raw) {
    try {
      var d = JSON.parse(String(raw))
      if (d && typeof d === "object" && !Array.isArray(d)) { cfg = d; return true }
    } catch (e) {}
    return false
  }

  function normalizeTerminal(t) {
    var out = {}
    for (var i = 0; i < terminalKeys.length; i++) {
      var key = terminalKeys[i]
      var v = t ? t[key] : undefined
      out[key] = (v === undefined || v === null) ? terminalDefaults[key] : v
    }
    return out
  }

  // At most this many terminals: each one is a VTE and a shell per monitor.
  readonly property int maxTerminals: 16

  // Files from before multiple terminals hold one terminal's keys at the
  // top level.
  function terminalsSetting() {
    var list = Array.isArray(cfg.terminals)
        ? cfg.terminals.filter(function(t) { return t !== null && typeof t === "object" }) : []
    if (list.length === 0) return [normalizeTerminal(cfg)]
    return list.slice(0, maxTerminals).map(normalizeTerminal)
  }

  // The whole file in the current shape: shared keys plus `terminals`.
  function migratedConfig() {
    var out = mergedConfig()
    out.terminals = terminalsSetting()
    return out
  }

  // One write at a time: a Process ignores running=true while it runs, so a
  // second quick edit (drag release right after a pick) would be dropped.
  // The latest pending JSON wins and is written when the current one exits.
  property string pendingWrite: ""

  function writeSettings(obj) {
    var json = JSON.stringify(obj || mergedConfig(), null, 2)
    if (writeProc.running) { pendingWrite = json; return }
    startWrite(json)
  }

  // The JSON goes over stdin to a fixed script, never into a command line:
  // nothing to quote, no argv size limit, and other users can't read the
  // settings through /proc. mktemp beside the target plus a rename keeps the
  // replace atomic; a symlinked settings file is refused, not followed.
  readonly property string writeScript: "set -e; d=$1; f=$2; mkdir -p -- \"$d\"; [ ! -L \"$f\" ]; "
      + "tmp=$(mktemp \"$d/.terminal-wallpaper.XXXXXX.tmp\"); trap 'rm -f -- \"$tmp\"' EXIT; "
      + "cat > \"$tmp\"; mv -T -- \"$tmp\" \"$f\"; trap - EXIT"

  function startWrite(json) {
    writeProc.payload = json
    writeProc.command = ["timeout", "-k", "5", "30", "bash", "-c", writeScript, "_",
                         home + "/.local/state/omarchy/terminal-wallpaper", settingsPath]
    writeProc.stdinEnabled = true
    writeProc.running = true
  }

  property Process writeProc: Process {
    id: writeProc
    property string payload: ""
    onStarted: {
      write(payload)
      payload = ""
      stdinEnabled = false
    }
    onExited: {
      if (root.pendingWrite === "") return
      var json = root.pendingWrite
      root.pendingWrite = ""
      root.startWrite(json)
    }
  }

  // Fresh install: neither the state dir nor the settings file exists yet.
  // FileView's QFileSystemWatcher can't arm against a nonexistent path, so the
  // first write (onLoadFailed -> writeSettings) would never be observed and cfg
  // would stay empty (menu stuck on defaults, edits no-op). Create the dir,
  // then reload once so the watcher re-arms against a real path and the file is
  // read; loaded stays false until a read succeeds, which also skips this
  // redundant reload on existing installs.
  Process {
    id: stateDirProc
    command: ["timeout", "-k", "5", "30", "mkdir", "-p", "--", root.stateHome + "/omarchy/terminal-wallpaper"]
    onExited: function(code) { if (code === 0 && !settingsFile.loaded) settingsFile.reload() }
  }

  FileView {
    id: settingsFile
    path: root.settingsPath
    watchChanges: true
    printErrors: false
    onLoaded: {
      // A file that doesn't parse -- a hand edit with a typo, or one caught
      // mid-write by an editor that empties it first -- is never rewritten:
      // that would replace the user's settings with defaults. Only a real
      // pre-1.1 single-terminal file (it always has `command`) is migrated.
      if (root.parseSettings(text()) && !Array.isArray(root.cfg.terminals) && root.cfg.command !== undefined)
        root.writeSettings(root.migratedConfig())
      root.nudgeHelper()
    }
    onFileChanged: reload()
    // Missing: a fresh install, or the user deleted it to start over. Either
    // way write the defaults, not whatever was last in memory.
    onLoadFailed: {
      root.cfg = ({})
      root.writeSettings(root.migratedConfig())
    }
  }

  // ------------------------------------------------------------- helper
  // term-bg.py is a plain child of omarchy-shell: respawned on exit, never
  // daemonized. A shell restart briefly hides the terminal (the stock
  // background plugin keeps the wallpaper) and the next spawn brings it back.
  property bool active: true
  // Nothing starts until the dependency check passes: without vte3 the helper
  // would crash on import and be respawned forever.
  property bool depsChecked: false
  property bool depsOk: false
  // Crash backoff: 1.2 s, doubling to a minute. A helper that stayed up for
  // half a minute counts as healthy again and starts over at 1.2 s.
  property int helperRestartDelay: 1200
  property double helperStartedAt: 0

  Process {
    id: helperProc
    command: ["python3", root.helperPath, "--config", root.settingsPath].concat(root.setting("debug") ? ["--debug"] : [])
    stderr: SplitParser {
      splitMarker: "\n"
      onRead: data => {
        var trimmed = String(data).trim()
        if (trimmed.length) root.logLine("helper stderr: " + trimmed)
      }
    }
    onExited: function(exitCode, exitStatus) {
      root.logLine("helper exited code=" + exitCode + " status=" + exitStatus)
      if (!root.active) return
      if (Date.now() - root.helperStartedAt > 30000) root.helperRestartDelay = 1200
      helperRestart.interval = root.helperRestartDelay
      helperRestart.restart()
      root.helperRestartDelay = Math.min(60000, root.helperRestartDelay * 2)
    }
  }

  // A restart goes through the dependency check, which starts the helper when
  // it passes: a package removed while the helper ran (it crashes on its next
  // start) is noticed here instead of being respawned on the backoff forever.
  Timer {
    id: helperRestart
    interval: 1200
    onTriggered: if (root.active && !helperProc.running) root.checkDeps()
  }

  // Pause on lock: SIGUSR1 = locked, SIGUSR2 = unlocked. term-bg.py ignores
  // both until its handlers are up, so a respawned helper gets the state
  // again once it has had time to start.
  readonly property bool sessionLocked: !!(shell && shell.sessionLocked)
  onSessionLockedChanged: sendLockState()

  function sendLockState() {
    if (helperProc.running) helperProc.signal(sessionLocked ? 10 : 12)
  }

  Connections {
    target: helperProc
    function onRunningChanged() {
      if (!helperProc.running) return
      root.helperStartedAt = Date.now()
      if (root.sessionLocked) lockResend.restart()
    }
  }

  Timer {
    id: lockResend
    interval: 3000
    onTriggered: root.sendLockState()
  }

  function nudgeHelper() {
    if (!root.active || !root.depsOk) return
    if (!helperProc.running) { helperProc.running = true; return }
    // SIGHUP makes the running helper re-read settings + colors.toml in
    // place. A full restart would tear the BOTTOM-layer surface down and
    // black-flash the terminal; only a crash should do that.
    helperProc.signal(1) // SIGHUP
  }

  function startHelper() {
    if (!root.active || !root.depsOk) return
    if (!helperProc.running) helperProc.running = true
  }

  function restartPlugin() {
    // Full helper restart: SIGKILL -> onExited -> helperRestart -> respawn.
    // Rebuilds the layer surfaces and re-runs the command from scratch (the
    // recovery path for a wedged terminal/child). Asked for, so no backoff.
    if (!root.active || !root.depsOk) return
    root.helperRestartDelay = 1200
    root.helperStartedAt = Date.now()
    if (helperProc.running) helperProc.signal(9)
    else helperProc.running = true
    // Also restart the menu: tear it down and rebuild it so the drafts
    // re-read from settings, scroll resets, and keyboard focus is re-taken
    // (recovers a wedged menu / stale drafts / lost focus).
    var wasOpen = root.menuOpen
    root.closeMenu()
    flick.contentY = 0
    if (wasOpen) Qt.callLater(function() { root.openMenu() })
  }

  Process {
    id: depCheck
    command: ["timeout", "-k", "5", "30", "python3", "-c", "import gi; gi.require_version('Vte','2.91'); gi.require_version('GtkLayerShell','0.1')"]
    onExited: function(code) {
      root.depsOk = (code === 0)
      root.depsChecked = true
      if (!root.depsOk && !root.depsWarned) {
        root.depsWarned = true
        depsNotify.running = true
      }
      if (root.depsOk) root.depsWarned = false
      root.startHelper()
    }
  }

  // Re-run the check on demand: after installing a missing package nothing
  // else would notice, since the plugin stays up across a package install.
  function checkDeps() {
    if (!depCheck.running) depCheck.running = true
  }

  // Without the packages nothing shows on the desktop at all, so say so once
  // each time they go missing (a fresh install included), pointing at the
  // menu's Install button. Fixed text; nothing from outside reaches it.
  property bool depsWarned: false
  Process {
    id: depsNotify
    command: ["timeout", "-k", "5", "10", "notify-send", "-a", "Terminal Wallpaper",
              "Terminal Wallpaper needs vte3 and gtk-layer-shell",
              "Double-click the desktop and press Install."]
  }

  // The menu's Install button. It opens Omarchy's own floating install
  // terminal (the one the system-update widget uses) on a fixed command, so
  // the package manager and its sudo prompt run in plain view, and only when
  // the user clicks. The launcher builds a `bash -c` string from its
  // argument, so the command must stay a constant; no IPC verb reaches it.
  readonly property string depsInstallCommand: "omarchy-pkg-add vte3 gtk-layer-shell"
  // Say what is about to run before sudo asks for the password. Built only
  // from the constant above, which holds no quotes.
  readonly property string depsInstallScript:
    "printf '%s\\n' 'Terminal Wallpaper is installing its dependencies:' '$ " + depsInstallCommand + "'; " + depsInstallCommand
  Process {
    id: depsInstallProc
    command: ["omarchy-launch-floating-terminal-with-presentation", root.depsInstallScript]
  }
  // The launcher returns at once, so a double click would open two install
  // terminals; clicks within ten seconds of a launch are ignored.
  property real depsInstallAt: 0
  function installDeps() {
    if (depsOk || depsInstallProc.running || Date.now() - depsInstallAt < 10000) return
    depsInstallAt = Date.now()
    depsInstallProc.running = true
    depsWatch.tries = 0
    depsWatch.restart()
    // The menu holds exclusive keyboard focus, so the terminal couldn't take
    // the password while it stayed open.
    closeMenu()
  }
  // The launcher detaches the terminal, so its exit says nothing about the
  // install. Re-check until the packages are present (the check starts the
  // helper), for at most ten minutes.
  Timer {
    id: depsWatch
    property int tries: 0
    interval: 3000
    repeat: true
    onTriggered: {
      if (root.depsOk || ++tries > 200) { stop(); return }
      root.checkDeps()
    }
  }

  // Change-wallpaper tile: delegates to the stock background switcher.
  Process {
    id: bgSwitchProc
    command: ["bash", "-c", "background=$(omarchy-theme-bg-switcher); [[ -n $background ]] && omarchy-theme-bg-set \"$background\""]
    onExited: wallpaperRefresh.restart()
  }

  // The wallpaper tile shows the file the background link points at. Reading
  // through the link's own path would let Image's cache keep the old picture
  // after a switch, so the link is resolved again whenever it may have
  // changed, and each read bumps a revision that defeats the cache even when
  // a new theme reuses the same file name.
  property string wallpaperPath: ""
  property int wallpaperRev: 0
  readonly property string wallpaperName: wallpaperPath.split("/").pop()
      .replace(/\.[^.]+$/, "").replace(/^\d+[-_]/, "").replace(/[-_]+/g, " ")

  function refreshWallpaper() {
    if (!wallpaperProc.running) wallpaperProc.running = true
  }

  Process {
    id: wallpaperProc
    command: ["timeout", "-k", "5", "30", "readlink", "-f", root.home + "/.local/state/omarchy/current/background"]
    stdout: StdioCollector {
      onStreamFinished: {
        root.wallpaperPath = String(text).trim()
        root.wallpaperRev++
      }
    }
  }

  // Theme and wallpaper switches move the link a moment after they start.
  Timer {
    id: wallpaperRefresh
    interval: 1000
    onTriggered: root.refreshWallpaper()
  }

  // Re-apply the terminal palette whenever the shell's Color singleton
  // changes. The stock omarchy.background calls Color.loadColors from its
  // themeTransition handler, so these signals fire on every theme switch.
  function themeChanged() {
    nudgeHelper()
    wallpaperRefresh.restart()
  }

  Connections {
    target: Commons.Color
    function onForegroundChanged() { root.themeChanged() }
    function onBackgroundChanged() { root.themeChanged() }
    function onAccentChanged() { root.themeChanged() }
    function onUrgentChanged() { root.themeChanged() }
    function onMutedChanged() { root.themeChanged() }
  }

  Component.onCompleted: {
    depCheck.running = true  // starts the helper once it passes
    stateDirProc.running = true
  }

  Component.onDestruction: {
    root.active = false
    helperRestart.stop()
    if (helperProc.running) helperProc.running = false
  }

  // ----------------------------------------------------------- death log
  Process { id: exitLogProc; command: [] }

  function logLine(msg: string) {
    // Opt-in like the helper's breadcrumb trail: only write the exits/stderr
    // log when debug is enabled. Default installs leave no log files behind.
    if (root.setting("debug") !== true) return
    if (exitLogProc.running) return
    // Single O_NOFOLLOW open: atomically rejects a symlinked target (ELOOP ->
    // OSError -> silent exit 0), so there is no check-then-open race. The old
    // bash `[ ! -L ] && printf >>` had a TOCTOU window between test and write.
    exitLogProc.command = ["timeout", "-k", "5", "30", "python3", "-c",
      "import os, stat, sys, time\n"
      + "p = sys.argv[2]\n"
      + "try:\n"
      // O_NONBLOCK: a FIFO planted at the path fails the open instead of
      // hanging; anything but a regular file is skipped; capped at 1 MiB.
      + "    fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0), 0o600)\n"
      + "except OSError:\n"
      + "    sys.exit(0)\n"
      + "try:\n"
      + "    st = os.fstat(fd)\n"
      + "    if not stat.S_ISREG(st.st_mode):\n"
      + "        sys.exit(0)\n"
      + "    if st.st_size > 1048576:\n"
      + "        os.ftruncate(fd, 0)\n"
      + "    os.write(fd, ('%s %s\\n' % (int(time.time()), sys.argv[1])).encode('utf-8', 'replace'))\n"
      + "finally:\n"
      + "    os.close(fd)",
      msg, home + "/.local/state/terminal-wallpaper-exits.log"]
    exitLogProc.running = true
  }

  // ------------------------------------------------------------ menu state
  property bool menuOpen: false
  property bool adding: false
  // The menu edits one terminal at a time: `selected` indexes draftTerminals,
  // and the draft* fields hold that terminal's values while it is selected
  // (storeDrafts writes them back before switching).
  property int selected: 0
  property var draftTerminals: terminalsSetting()
  property string draftCommand: String(terminalDefaults.command)
  // True while the command field holds text that came over IPC (setCommand)
  // rather than from the user. Until the user types in the field or presses
  // Run, every save keeps the terminal's saved command, so no other control
  // (a nudge, a slider, a tab switch) can apply the injected text.
  property bool commandFromIpc: false
  property real draftFontSize: terminalDefaults.fontSize
  property real draftOpacity: terminalDefaults.bgOpacity
  property real draftPosX: terminalDefaults.posX
  property real draftPosY: terminalDefaults.posY
  property real draftSizeX: terminalDefaults.sizeX
  property real draftSizeY: terminalDefaults.sizeY
  property bool draftInteractive: terminalDefaults.interactive
  property int draftRunId: 0
  property bool draftAutoRestart: setting("autoRestart") === true
  property bool draftPause: setting("pauseWhenCovered") !== false
  property var draftQuickPicks: quickPicksSetting()

  readonly property int maxQuickPicks: 64

  // Only well-formed picks, at most maxQuickPicks: a hand-edited entry that
  // isn't {label, command} strings is dropped instead of breaking the menu.
  function quickPicksSetting() {
    var v = setting("quickPicks")
    if (!Array.isArray(v)) return defaults.quickPicks
    return v.filter(function(p) {
      return p !== null && typeof p === "object" && typeof p.label === "string" && typeof p.command === "string"
    }).slice(0, maxQuickPicks)
  }

  function num(v, fallback) {
    var n = Number(v)
    return isFinite(n) ? n : fallback
  }

  function loadDrafts(k) {
    selected = k
    var t = draftTerminals[k]
    draftCommand = String(t.command)
    commandFromIpc = false
    draftFontSize = num(t.fontSize, terminalDefaults.fontSize)
    draftOpacity = num(t.bgOpacity, terminalDefaults.bgOpacity)
    draftPosX = num(t.posX, terminalDefaults.posX)
    draftPosY = num(t.posY, terminalDefaults.posY)
    draftSizeX = num(t.sizeX, terminalDefaults.sizeX)
    draftSizeY = num(t.sizeY, terminalDefaults.sizeY)
    draftInteractive = t.interactive === true
    draftRunId = num(t.runId, 0)
  }

  function terminalFromDrafts() {
    return {
      command: commandFromIpc ? savedCommand(selected) : draftCommand,
      posX: draftPosX, posY: draftPosY, sizeX: draftSizeX, sizeY: draftSizeY,
      fontSize: draftFontSize,
      bgOpacity: draftOpacity,
      interactive: draftInteractive,
      runId: draftRunId
    }
  }

  function savedCommand(k) {
    var t = terminalsSetting()[k]
    return t ? String(t.command) : String(terminalDefaults.command)
  }

  function storeDrafts() {
    var next = draftTerminals.slice()
    next[selected] = terminalFromDrafts()
    draftTerminals = next
  }

  function clampIndex(k) {
    return Math.max(0, Math.min(draftTerminals.length - 1, Math.round(num(k, 0))))
  }

  function selectTerminal(k) {
    k = clampIndex(k)
    if (k === selected) return
    storeDrafts()
    loadDrafts(k)
    adding = false
    checkMissing()
  }

  function addTerminal() {
    if (draftTerminals.length >= maxTerminals) return
    storeDrafts()
    draftTerminals = draftTerminals.concat([normalizeTerminal(newTerminalDefaults)])
    loadDrafts(draftTerminals.length - 1)
    commit()
    checkMissing()
  }

  function removeTerminal(k) {
    if (draftTerminals.length <= 1) return
    storeDrafts()
    var next = draftTerminals.slice()
    next.splice(k, 1)
    var keep = selected > k ? selected - 1 : Math.min(selected, next.length - 1)
    draftTerminals = next
    loadDrafts(keep)
    commit()
    checkMissing()
  }

  function tabCommand(k) {
    if (k === selected) return draftCommand
    return draftTerminals[k] ? String(draftTerminals[k].command) : ""
  }

  // A tab is named after its quick pick, else the program it runs.
  function tabLabel(k) {
    var command = tabCommand(k)
    var pick = pickFor(command)
    if (pick) return String(pick.label)
    return binOf(command) || ("Terminal " + (k + 1))
  }

  function beginEdit() {
    draftTerminals = terminalsSetting()
    draftAutoRestart = setting("autoRestart") === true
    draftPause = setting("pauseWhenCovered") !== false
    draftQuickPicks = quickPicksSetting()
    loadDrafts(clampIndex(selected))
  }

  function openMenu() {
    beginEdit()
    adding = false
    menuOpen = true
    checkDeps()  // packages may have been installed or removed since
    checkMissing()
    refreshWallpaper()
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  // Double-clicking a terminal on the desktop opens the menu on its tab.
  function openTerminalMenu(k) {
    if (menuOpen) { selectTerminal(k); return }
    selected = Math.max(0, Math.round(num(k, 0)))  // clamped by beginEdit
    openMenu()
  }

  function closeMenu() {
    menuOpen = false
  }

  // ------------------------------------------------- frames on the desktop
  property int hoverIndex: -1

  function terminalRect(k) {
    var t = k === selected ? terminalFromDrafts() : draftTerminals[k]
    return { x: num(t.posX, 0), y: num(t.posY, 0), w: num(t.sizeX, 100), h: num(t.sizeY, 100) }
  }

  function inRect(r, x, y) {
    return x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h
  }

  // Drawn order in the editor: desktop stacking, with the selected terminal
  // raised to the top so its corners are always reachable.
  function drawOrder() {
    var order = []
    for (var k = 0; k < draftTerminals.length; k++) if (k !== selected) order.push(k)
    order.push(selected)
    return order
  }

  // Buried: the frames drawn above it cover every part of it, so it has no
  // exposed surface to click. Judged in drawn order, not desktop order: the
  // raised selected frame can bury a terminal that sits above it on the
  // desktop. Same sampling as term-bg.py's _covered_by.
  function buried(k, order) {
    var above = order.slice(order.indexOf(k) + 1).map(function(j) { return terminalRect(j) })
    if (above.length === 0) return false
    var r = terminalRect(k), n = 12
    for (var a = 0; a <= n; a++) {
      for (var b = 0; b <= n; b++) {
        var px = r.x + r.w * a / n, py = r.y + r.h * b / n
        if (!above.some(function(o) { return inRect(o, px, py) })) return false
      }
    }
    return true
  }

  // The terminal a click at (x, y) % picks, -1 for none: the topmost frame
  // there as drawn, unless a terminal under it is buried, which could never
  // be picked otherwise. term-bg.py's terminal_at applies the same rule to
  // double-clicks on the desktop, in desktop order.
  function terminalAt(x, y) {
    var order = drawOrder()
    var top = -1, hidden = -1
    for (var i = order.length - 1; i >= 0; i--) {
      var t = order[i]
      if (!inRect(terminalRect(t), x, y)) continue
      if (top === -1) top = t
      else if (hidden === -1 && buried(t, order)) hidden = t
    }
    return hidden !== -1 ? hidden : top
  }

  function commit() {
    if (!cfg || Object.keys(cfg).length === 0) return
    // Persist the current draft values immediately. writeSettings ->
    // FileView onFileChanged -> nudgeHelper (SIGHUP) -> the helper re-applies
    // in place, so every control can live-apply without an explicit Apply button.
    var next = migratedConfig()
    var list = draftTerminals.slice()
    list[selected] = terminalFromDrafts()
    next.terminals = list
    next.autoRestart = draftAutoRestart
    next.pauseWhenCovered = draftPause
    next.quickPicks = draftQuickPicks
    writeSettings(next)
  }

  // Keyboard nudges in the editor repeat fast; a size change respawns the
  // command, so settle on the last press instead of writing every step.
  Timer {
    id: commitSoon
    interval: 300
    onTriggered: root.commit()
  }

  // Run button / Enter in the command field. A changed command respawns that
  // terminal through the SIGHUP reload; an unchanged one bumps its runId,
  // which the helper reads as "run it again", leaving the others running.
  function runCommand() {
    commandFromIpc = false
    var saved = terminalsSetting()[selected]
    if (saved && draftCommand === String(saved.command)) draftRunId = draftRunId + 1
    commit()
    checkMissing()
  }

  // ---------------------------------------------------------- quick picks
  function pickQuick(pick) {
    draftCommand = String(pick.command)
    runCommand()
  }

  function addQuickPick(label, command) {
    label = String(label || "").trim().slice(0, 40)
    command = String(command || "").trim().slice(0, 4096)
    if (label === "" || command === "" || draftQuickPicks.length >= maxQuickPicks) return
    draftQuickPicks = draftQuickPicks.concat([{ label: label, command: command }])
    adding = false
    commit()
    checkMissing()
  }

  function removeQuickPick(index) {
    var next = draftQuickPicks.slice()
    next.splice(index, 1)
    draftQuickPicks = next
    commit()
  }

  // The program a command starts, for the not-installed check. Shell keywords
  // and VAR=value prefixes get no check rather than a guess, so a loop like
  // the screensaver's needs its pick's `bin`.
  readonly property var shellWords: ["while", "until", "for", "if", "case", "do", "then", "{", "(", "!", "time", "exec"]

  function binOf(command) {
    var m = String(command || "").match(/^\s*([^\s;|&()<>]+)/)
    if (!m) return ""
    var word = m[1]
    if (shellWords.indexOf(word) !== -1 || word.indexOf("=") !== -1) return ""
    return word
  }

  function pickBin(pick) {
    return pick && pick.bin ? String(pick.bin) : binOf(pick ? pick.command : "")
  }

  function pickFor(command) {
    for (var i = 0; i < draftQuickPicks.length; i++) {
      if (draftQuickPicks[i].command === command) return draftQuickPicks[i]
    }
    return null
  }

  function pickMissing(pick) {
    var bin = pickBin(pick)
    return bin !== "" && missingBins[bin] === true
  }

  readonly property var currentPick: pickFor(draftCommand)
  readonly property string commandBin: currentPick ? pickBin(currentPick) : binOf(draftCommand)
  readonly property bool commandMissing: commandBin !== "" && missingBins[commandBin] === true
  readonly property string commandInstall: currentPick && currentPick.install ? String(currentPick.install) : ""

  property var missingBins: ({})
  property bool missingRecheck: false

  // Same login PATH the helper's `bash -lc` runs the command with.
  function checkMissing() {
    var bins = []
    function add(b) { if (b !== "" && bins.indexOf(b) === -1) bins.push(b) }
    for (var i = 0; i < draftQuickPicks.length; i++) add(pickBin(draftQuickPicks[i]))
    add(commandBin)
    if (bins.length === 0) { missingBins = ({}); return }
    if (missingProc.running) { missingRecheck = true; return }
    missingProc.command = ["timeout", "-k", "5", "30", "bash", "-lc", "for b; do command -v -- \"$b\" >/dev/null 2>&1 || printf '%s\\n' \"$b\"; done", "_"].concat(bins)
    missingProc.running = true
  }

  Process {
    id: missingProc
    stdout: StdioCollector {
      onStreamFinished: {
        var out = {}
        String(text).split("\n").forEach(function(b) { if (b !== "") out[b] = true })
        root.missingBins = out
      }
    }
    onExited: {
      if (!root.missingRecheck) return
      root.missingRecheck = false
      root.checkMissing()
    }
  }

  // -------------------------------------------------------------- layout
  function geometryPreset(name) {
    if (name === "large") return { x: 10, y: 10, w: 80, h: 80 }
    if (name === "small") return { x: 25, y: 25, w: 50, h: 50 }
    return { x: 0, y: 0, w: 100, h: 100 } // fullscreen
  }

  function applyGeometry(name) {
    var p = geometryPreset(name)
    draftPosX = p.x
    draftPosY = p.y
    draftSizeX = p.w
    draftSizeY = p.h
  }

  function isGeometry(name) {
    var p = geometryPreset(name)
    return draftPosX === p.x && draftPosY === p.y && draftSizeX === p.w && draftSizeY === p.h
  }

  // Sizes only, all centred; dragging (with edge and centre snapping) places
  // a terminal anywhere else.
  readonly property var presetNames: [
    { id: "fullscreen", label: "Full screen", tip: "The whole screen" },
    { id: "large", label: "Large", tip: "80% of the screen, centred" },
    { id: "small", label: "Small", tip: "Half the screen's width and height, centred" }
  ]

  // Geometry is % of the bar-free screen area (1% ≈ 19px on a 1920px
  // display), clamped so the terminal never leaves the screen.
  readonly property real nudgeStep: 1
  readonly property real minSize: 10

  function round1(v) { return Math.round(v * 10) / 10 }

  function nudge(dx, dy) {
    draftPosX = Math.max(0, Math.min(100 - draftSizeX, draftPosX + dx))
    draftPosY = Math.max(0, Math.min(100 - draftSizeY, draftPosY + dy))
    commitSoon.restart()
  }

  function setSize(w, h) {
    draftSizeX = Math.max(minSize, Math.min(100, Math.round(w)))
    draftSizeY = Math.max(minSize, Math.min(100, Math.round(h)))
    // Keep the terminal on-screen: pull position back in if enlarging
    // would push the far edge past the display.
    draftPosX = Math.min(draftPosX, 100 - draftSizeX)
    draftPosY = Math.min(draftPosY, 100 - draftSizeY)
    commitSoon.restart()
  }

  // Within 1% of an edge or the centre line, snap to it.
  function snapAxis(pos, size) {
    if (Math.abs(pos) < 1) return 0
    if (Math.abs(pos + size - 100) < 1) return 100 - size
    if (Math.abs(pos + size / 2 - 50) < 1) return 50 - size / 2
    return pos
  }

  function moveTo(x, y) {
    draftPosX = round1(snapAxis(Math.max(0, Math.min(100 - draftSizeX, x)), draftSizeX))
    draftPosY = round1(snapAxis(Math.max(0, Math.min(100 - draftSizeY, y)), draftSizeY))
  }

  // Drag one corner to (x, y) in %; the opposite corner stays where `start`
  // ({x, y, w, h} at press) had it.
  function resizeCorner(left, top, x, y, start) {
    var x0 = start.x, y0 = start.y, x1 = start.x + start.w, y1 = start.y + start.h
    if (left) x0 = Math.max(0, Math.min(x1 - minSize, x))
    else x1 = Math.min(100, Math.max(x0 + minSize, x))
    if (top) y0 = Math.max(0, Math.min(y1 - minSize, y))
    else y1 = Math.min(100, Math.max(y0 + minSize, y))
    draftPosX = round1(x0)
    draftPosY = round1(y0)
    draftSizeX = round1(x1 - x0)
    draftSizeY = round1(y1 - y0)
  }

  // ----------------------------------------------------------------- IPC
  IpcHandler {
    target: "terminal-wallpaper"

    function open() { root.openMenu() }
    function openTerminal(index: int) { root.openTerminalMenu(index) }
    function close() { root.closeMenu() }
    function toggle() { root.menuOpen ? root.closeMenu() : root.openMenu() }
    // Re-checks dependencies too: the usual reason to press Refresh is that they were just installed.
    function refresh() { root.checkDeps(); root.nudgeHelper() }
    // Fills the first terminal's command field and opens the menu on it, so
    // applying it takes the user's own Run. Anything that can reach this IPC
    // must not be able to store a command that runs at every login unseen:
    // commandFromIpc keeps every other save on the saved command, and the
    // text is flattened to one visible line (controls, line and paragraph
    // separators, invisible format and bidi characters, runs of whitespace)
    // so nothing can hide past the start of the field.
    function setCommand(command: string): string {
      var c = String(command)
        .replace(/[\x00-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]/g, " ")
        .replace(/\s+/g, " ").trim().slice(0, 4096)
      root.openTerminalMenu(0)
      root.draftCommand = c
      root.commandFromIpc = true
      return "opened the menu with it filled in; press Run to apply"
    }
    function status(): string {
      return JSON.stringify({
        commands: root.terminalsSetting().map(function(t) { return t.command }),
        helper: helperProc.running,
        deps: root.depsOk
      })
    }
  }

  // ----------------------------------------------------------- config menu
  // Section titles stand out; field labels inside a section step back.
  component SectionTitle: Text {
    textFormat: Text.PlainText
    color: Commons.Color.menu.text
    font.family: Style.font.family
    font.pixelSize: Style.font.body
    font.bold: true
  }

  component FieldLabel: Text {
    textFormat: Text.PlainText
    color: Commons.Color.muted
    font.family: Style.font.family
    font.pixelSize: Style.font.bodySmall
  }

  // A bordered pill with a remove badge that appears on hover: terminal tabs
  // and quick picks. The badge sits in reserved room top-right, so hovering
  // it stays inside the chip.
  component Chip: Item {
    id: chip
    property string text: ""
    property string tooltipText: ""
    property string removeTip: ""
    property bool selected: false
    property bool dimmed: false
    property bool removable: true
    signal clicked()
    signal removeClicked()
    readonly property real badge: Style.space(16)
    width: chipButton.implicitWidth + badge / 2
    height: chipButton.implicitHeight + badge / 2

    HoverHandler { id: chipHover }

    Button {
      id: chipButton
      anchors.left: parent.left
      anchors.bottom: parent.bottom
      text: chip.text
      bordered: true
      selected: chip.selected
      foreground: chip.dimmed ? Commons.Color.muted : Commons.Color.menu.text
      tooltipText: chip.tooltipText
      onClicked: chip.clicked()
    }
    Button {
      visible: chip.removable && chipHover.hovered
      anchors.right: parent.right
      anchors.top: parent.top
      width: chip.badge
      height: chip.badge
      horizontalPadding: 0
      verticalPadding: 0
      text: "×"
      fontSize: Style.font.bodySmall
      bordered: true
      background: Commons.Color.menu.background
      foreground: Commons.Color.menu.text
      tooltipText: chip.removeTip
      onClicked: chip.removeClicked()
    }
  }

  // A browser-style tab: a trapezoid angled on both sides. The selected tab
  // takes the panel's solid fill and border and reaches one border width down
  // over the panel's top edge, so tab and panel read as one surface.
  component Tab: Item {
    id: tab
    property string text: ""
    property bool selected: false
    property bool closable: true
    property color fill: "transparent"
    property color edge: "transparent"
    property real edgeWidth: 1
    signal clicked()
    signal closeClicked()
    readonly property real slant: Style.space(12)
    readonly property real inset: Style.space(8)
    implicitWidth: 2 * slant + 2 * inset + tabText.implicitWidth + (closable ? closeButton.width : 0)
    implicitHeight: tabText.implicitHeight + Style.space(14)
    z: selected ? 2 : 0

    HoverHandler { id: tabHover; cursorShape: Qt.PointingHandCursor }

    Shape {
      id: tabShape
      width: tab.width
      height: tab.height + (tab.selected ? tab.edgeWidth : 0)
      layer.enabled: true
      layer.samples: 4
      ShapePath {
        fillColor: tab.selected ? tab.fill : (tabHover.hovered ? Qt.alpha(tab.edge, 0.12) : "transparent")
        strokeColor: tab.selected ? tab.edge : Qt.alpha(tab.edge, tabHover.hovered ? 0.7 : 0.35)
        strokeWidth: tab.edgeWidth
        startX: 0
        startY: tabShape.height
        PathLine { x: tab.slant; y: tab.edgeWidth / 2 }
        PathLine { x: tab.width - tab.slant; y: tab.edgeWidth / 2 }
        PathLine { x: tab.width; y: tabShape.height }
      }
    }

    Text {
      id: tabText
      x: tab.slant + tab.inset
      anchors.verticalCenter: parent.verticalCenter
      width: tab.width - x - tab.slant - tab.inset - (tab.closable ? closeButton.width : 0)
      text: tab.text
      textFormat: Text.PlainText
      elide: Text.ElideRight
      color: tab.selected ? Commons.Color.menu.text : Commons.Color.muted
      font.family: Style.font.family
      font.pixelSize: Style.font.body
      font.bold: tab.selected
    }

    MouseArea { anchors.fill: parent; onClicked: tab.clicked() }

    Button {
      id: closeButton
      visible: tab.closable && (tab.selected || tabHover.hovered)
      anchors.right: parent.right
      anchors.rightMargin: tab.slant
      anchors.verticalCenter: parent.verticalCenter
      width: Style.space(18)
      height: width
      horizontalPadding: 0
      verticalPadding: 0
      text: "×"
      fontSize: Style.font.bodySmall
      foreground: Commons.Color.menu.text
      tooltipText: "Remove this terminal"
      onClicked: tab.closeClicked()
    }
  }

  // ------------------------------------------------------------- the menu
  // One overlay while the menu is open: every terminal's frame on the desktop,
  // editable in place, under a menu card dragged by its title. ExclusionMode
  // .Normal keeps the window out of the bar's exclusive zone, the same
  // bar-free area term-bg.py measures posX/sizeX against, so each frame lands
  // exactly on its terminal.
  PanelWindow {
    id: menuWin
    visible: root.menuOpen
    anchors { top: true; bottom: true; left: true; right: true }
    color: "transparent"
    exclusionMode: ExclusionMode.Normal
    exclusiveZone: 0

    WlrLayershell.namespace: "omarchy-terminal-wallpaper-menu"
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: visible ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None

    Item {
      id: editorArea
      anchors.fill: parent

      // Hover, pick and move. terminalAt decides which terminal a point
      // takes; the hovered frame lights up so it's clear what a click picks.
      MouseArea {
        id: frameMouse
        anchors.fill: parent
        // Without the packages there are no terminals to pick or move, so the
        // desktop frames and their handles stay hidden until the check passes.
        visible: root.depsOk
        hoverEnabled: true
        property bool dragging: false
        property point press
        property point start
        function pct(mouse) { return Qt.point(mouse.x / width * 100, mouse.y / height * 100) }
        cursorShape: dragging ? Qt.ClosedHandCursor
                   : root.hoverIndex === -1 ? Qt.ArrowCursor
                   : root.hoverIndex === root.selected ? Qt.OpenHandCursor : Qt.PointingHandCursor
        onPositionChanged: function(mouse) {
          var p = pct(mouse)
          if (dragging) root.moveTo(start.x + p.x - press.x, start.y + p.y - press.y)
          else root.hoverIndex = root.terminalAt(p.x, p.y)
        }
        onExited: if (!dragging) root.hoverIndex = -1
        onPressed: function(mouse) {
          var p = pct(mouse)
          var k = root.terminalAt(p.x, p.y)
          if (k === -1) return
          root.selectTerminal(k)
          press = p
          start = Qt.point(root.draftPosX, root.draftPosY)
          dragging = true
        }
        onReleased: {
          if (!dragging) return
          dragging = false
          // A plain click only selects; a drag writes the new position.
          if (root.draftPosX !== start.x || root.draftPosY !== start.y) root.commit()
        }
      }

      // The other terminals, in stacking order.
      Repeater {
        model: root.draftTerminals.length
        Rectangle {
          id: other
          required property int index
          readonly property var entry: root.draftTerminals[index] || root.terminalDefaults
          readonly property bool hot: root.hoverIndex === index
          visible: root.depsOk && index !== root.selected
          x: editorArea.width * root.num(entry.posX, 0) / 100
          y: editorArea.height * root.num(entry.posY, 0) / 100
          width: editorArea.width * root.num(entry.sizeX, 100) / 100
          height: editorArea.height * root.num(entry.sizeY, 100) / 100
          color: Qt.alpha(hot ? Commons.Color.accent : Commons.Color.muted, hot ? 0.12 : 0.06)
          border.color: hot ? Commons.Color.accent : Commons.Color.muted
          border.width: Math.max(hot ? 2 : 1, Style.space(hot ? 2 : 1))

          Rectangle {
            anchors.centerIn: parent
            width: otherLabel.implicitWidth + Style.space(16)
            height: otherLabel.implicitHeight + Style.space(8)
            radius: Style.cornerRadius
            color: Commons.Color.menu.background
            Text {
              id: otherLabel
              anchors.centerIn: parent
              text: root.tabLabel(other.index) + (other.hot ? " · click to edit" : "")
              textFormat: Text.PlainText
              color: other.hot ? Commons.Color.menu.text : Commons.Color.muted
              font.family: Style.font.family
              font.pixelSize: Style.font.body
            }
          }
        }
      }

      // The selected terminal, drawn on top with its resize corners.
      Rectangle {
        id: frame
        visible: root.depsOk
        x: editorArea.width * root.draftPosX / 100
        y: editorArea.height * root.draftPosY / 100
        width: editorArea.width * root.draftSizeX / 100
        height: editorArea.height * root.draftSizeY / 100
        color: Qt.alpha(Commons.Color.accent, root.hoverIndex === root.selected ? 0.16 : 0.10)
        border.color: Commons.Color.accent
        border.width: Math.max(2, Style.space(2))

        Rectangle {
          anchors.centerIn: parent
          width: sizeLabel.implicitWidth + Style.space(16)
          height: sizeLabel.implicitHeight + Style.space(8)
          radius: Style.cornerRadius
          color: Commons.Color.menu.background
          Text {
            id: sizeLabel
            anchors.centerIn: parent
            text: root.tabLabel(root.selected) + " · " + Math.round(root.draftSizeX) + "% × " + Math.round(root.draftSizeY) + "%"
            textFormat: Text.PlainText
            color: Commons.Color.menu.text
            font.family: Style.font.family
            font.pixelSize: Style.font.body
          }
        }

        Repeater {
          model: [{ l: true, t: true }, { l: false, t: true }, { l: true, t: false }, { l: false, t: false }]

          Rectangle {
            id: handle
            required property var modelData
            width: Style.space(14)
            height: width
            color: Commons.Color.accent
            // Centred on the corner, but kept on screen when the frame
            // touches an edge (Full screen would clip them otherwise).
            x: modelData.l ? Math.max(-frame.x, -width / 2) : Math.min(editorArea.width - frame.x, frame.width + width / 2) - width
            y: modelData.t ? Math.max(-frame.y, -height / 2) : Math.min(editorArea.height - frame.y, frame.height + height / 2) - height

            MouseArea {
              anchors.fill: parent
              anchors.margins: -Style.space(6)
              cursorShape: handle.modelData.l === handle.modelData.t ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
              property var start: ({})
              onPressed: start = { x: root.draftPosX, y: root.draftPosY, w: root.draftSizeX, h: root.draftSizeY }
              onPositionChanged: function(mouse) {
                if (!pressed) return
                var p = mapToItem(editorArea, mouse.x, mouse.y)
                root.resizeCorner(handle.modelData.l, handle.modelData.t,
                                  p.x / editorArea.width * 100, p.y / editorArea.height * 100, start)
              }
              onReleased: root.commit()
            }
          }
        }
      }

      BorderSurface {
        id: card
        // Centred until dragged: the DragHandler assigning x/y replaces these.
        x: Math.round((editorArea.width - width) / 2)
        y: Math.round((editorArea.height - height) / 2)
        width: Math.min(editorArea.width - Style.space(64), Style.space(480))
        height: Math.min(editorArea.height - Style.space(48),
                         header.height + flick.anchors.topMargin + contentColumn.implicitHeight
                         + card.contentTopInset + card.contentBottomInset)
        color: Commons.Color.menu.background
        borderSpec: Border.localOrSurfaceSpec("menu", "border", Commons.Color.menu.border, Commons.Color.menu.border, Math.max(1, Style.space(2)))
        radius: Style.cornerRadius
        padding: Style.spacing.panelPadding
        // Once dragged (the centring binding is gone), growing content such as
        // the add form must not push the card off screen. Before that, the
        // binding keeps it centred; assigning y here would break it.
        property bool dragged: false
        onHeightChanged: if (dragged && y + height > editorArea.height) y = Math.max(0, editorArea.height - height)

        // Keeps clicks and hover over the card away from the frames below.
        MouseArea { anchors.fill: parent; hoverEnabled: true; onClicked: function(mouse) { mouse.accepted = true } }

        Item {
          id: keyCatcher
          anchors.fill: parent
          anchors.topMargin: card.contentTopInset
          anchors.rightMargin: card.contentRightInset
          anchors.bottomMargin: card.contentBottomInset
          anchors.leftMargin: card.contentLeftInset
          focus: true

          // After the focused item, so a text field keeps its own arrow keys.
          Keys.priority: Keys.AfterItem
          Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Escape) {
              if (root.adding) root.adding = false
              else root.closeMenu()
              event.accepted = true
              return
            }
            var dx = event.key === Qt.Key_Left ? -root.nudgeStep : event.key === Qt.Key_Right ? root.nudgeStep : 0
            var dy = event.key === Qt.Key_Up ? -root.nudgeStep : event.key === Qt.Key_Down ? root.nudgeStep : 0
            if (dx === 0 && dy === 0 || !root.depsOk) return
            if (event.modifiers & Qt.ShiftModifier) root.setSize(root.draftSizeX + dx, root.draftSizeY + dy)
            else root.nudge(dx, dy)
            event.accepted = true
          }

          // A window title bar: drag it to move the card.
          Item {
            id: header
            width: parent.width
            height: Math.max(titleText.implicitHeight, windowButtons.implicitHeight) + Style.spacing.lg
            HoverHandler { cursorShape: Qt.SizeAllCursor }
            DragHandler {
              target: card
              xAxis.minimum: 0
              xAxis.maximum: editorArea.width - card.width
              yAxis.minimum: 0
              yAxis.maximum: editorArea.height - card.height
              onActiveChanged: if (active) card.dragged = true
            }
            Text {
              id: gripGlyph
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              text: "⠿"
              color: Commons.Color.muted
              font.family: Style.font.family
              font.pixelSize: Style.font.body
            }
            Text {
              id: titleText
              anchors.left: gripGlyph.right
              anchors.leftMargin: Style.spacing.sm
              anchors.verticalCenter: parent.verticalCenter
              text: "Terminal Wallpaper"
              color: Commons.Color.menu.text
              font.family: Style.font.family
              font.pixelSize: Style.font.heading
              font.bold: true
            }
            Row {
              id: windowButtons
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.spacing.xs
              Button {
                iconText: "󰑓"
                tooltipText: "Restart the terminals"
                foreground: Commons.Color.menu.text
                onClicked: root.restartPlugin()
              }
              Button {
                iconText: "󰅖"
                tooltipText: "Close (Esc)"
                foreground: Commons.Color.menu.text
                onClicked: root.closeMenu()
              }
            }
            PanelSeparator {
              anchors.bottom: parent.bottom
              width: parent.width
              foreground: Commons.Color.menu.text
            }
          }

          Flickable {
            id: flick
            anchors.top: header.bottom
            anchors.topMargin: Style.spacing.md
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            contentWidth: contentColumn.width
            contentHeight: contentColumn.height
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Column {
              id: contentColumn
              width: flick.width
              spacing: Style.spacing.lg

              Column {
                visible: root.depsChecked && !root.depsOk
                width: parent.width
                spacing: Style.spacing.sm
                Text {
                  text: "Terminal Wallpaper needs vte3 and gtk-layer-shell. Install opens a terminal that runs this and asks for your password:"
                  textFormat: Text.PlainText
                  color: Commons.Color.urgent
                  font.family: Style.font.family
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                  width: parent.width
                }
                Row {
                  // Inset so the button's outline isn't cut by the scroll
                  // area's clip at the card's edge.
                  width: parent.width - Math.max(2, Style.space(2))
                  spacing: Style.spacing.sm
                  TextField {
                    width: parent.width - installButton.width - parent.spacing
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.depsInstallCommand
                    readOnly: true
                    selectByMouse: true
                    foreground: Commons.Color.menu.text
                  }
                  Button {
                    id: installButton
                    text: "Install"
                    bordered: true
                    foreground: Commons.Color.menu.text
                    tooltipText: "Install the missing packages in a terminal"
                    anchors.verticalCenter: parent.verticalCenter
                    onClicked: root.installDeps()
                  }
                }
              }

              // --------------------------------------------- terminals
              // Browser-style tabs on a panel that holds everything belonging
              // to the selected tab.
              Item {
                id: tabbedSection
                // Everything about the terminals is useless until the packages
                // are installed; the dependency notice above is all there is.
                visible: root.depsOk
                readonly property real edge: Math.max(1, Style.space(1))
                // Opaque, so the selected tab can cover the panel's top edge.
                readonly property color panelFill: Qt.tint(Commons.Color.menu.background, Qt.alpha(Commons.Color.menu.text, 0.07))
                readonly property color panelEdge: Qt.alpha(Commons.Color.menu.text, 0.35)
                width: parent.width
                height: tabRow.height - edge + tabPanel.height

                Rectangle {
                  id: tabPanel
                  readonly property real pad: Style.spacing.md
                  y: tabRow.height - tabbedSection.edge
                  width: parent.width
                  height: panelColumn.implicitHeight + 2 * pad
                  radius: Style.cornerRadius
                  color: tabbedSection.panelFill
                  border.color: tabbedSection.panelEdge
                  border.width: tabbedSection.edge

                  Column {
                    id: panelColumn
                    x: tabPanel.pad
                    y: tabPanel.pad
                    width: tabPanel.width - 2 * tabPanel.pad
                    spacing: Style.spacing.lg

                    // ----------------------------------------- command
                    Column {
                      width: parent.width
                      spacing: Style.spacing.xs
                      SectionTitle { text: "Command" }
                      FieldLabel {
                        text: "Runs in this terminal on your wallpaper. Press Enter or Run to apply."
                        wrapMode: Text.WordWrap
                        width: parent.width
                      }
                      Row {
                        width: parent.width
                        spacing: Style.spacing.sm
                        TextField {
                          id: commandField
                          width: parent.width - runButton.width - parent.spacing
                          anchors.verticalCenter: parent.verticalCenter
                          text: root.draftCommand
                          placeholderText: "e.g. btop, cmatrix, fastfetch"
                          foreground: Commons.Color.menu.text
                          // Show the start of a long command, not its tail.
                          onTextChanged: if (!activeFocus) cursorPosition = 0
                          onTextEdited: { root.draftCommand = text; root.commandFromIpc = false }
                          onEditingFinished: { root.commit(); root.checkMissing() }
                          Keys.onReturnPressed: root.runCommand()
                          Keys.onEnterPressed: root.runCommand()
                        }
                        Button {
                          id: runButton
                          text: "Run"
                          bordered: true
                          foreground: Commons.Color.menu.text
                          tooltipText: "Apply and re-run the command"
                          anchors.verticalCenter: parent.verticalCenter
                          onClicked: root.runCommand()
                        }
                      }
                      Text {
                        visible: root.commandMissing
                        text: root.commandBin + " isn't installed." + (root.commandInstall !== "" ? " Install it with:" : "")
                        textFormat: Text.PlainText
                        color: Commons.Color.urgent
                        font.family: Style.font.family
                        font.pixelSize: Style.font.bodySmall
                        wrapMode: Text.WordWrap
                        width: parent.width
                      }
                      TextField {
                        visible: root.commandMissing && root.commandInstall !== ""
                        width: parent.width
                        text: root.commandInstall
                        readOnly: true
                        selectByMouse: true
                        foreground: Commons.Color.menu.text
                      }
                    }

                    // ------------------------------------- quick picks
                    Column {
                      width: parent.width
                      spacing: Style.spacing.sm
                      SectionTitle { text: "Quick picks" }
                      Flow {
                        width: parent.width
                        spacing: Style.spacing.sm

                        Repeater {
                          model: root.draftQuickPicks
                          Chip {
                            required property var modelData
                            required property int index
                            text: modelData.label
                            selected: root.draftCommand === modelData.command
                            dimmed: root.pickMissing(modelData)
                            tooltipText: root.pickMissing(modelData) ? "Not installed" : modelData.command
                            removeTip: "Remove " + modelData.label
                            onClicked: root.pickQuick(modelData)
                            onRemoveClicked: root.removeQuickPick(index)
                          }
                        }

                        Chip {
                          text: "+"
                          removable: false
                          selected: root.adding
                          tooltipText: "Add a quick pick"
                          onClicked: {
                            root.adding = !root.adding
                            if (!root.adding) return
                            newLabel.text = ""
                            // Offer to save what's running, unless it's a pick already.
                            newCommand.text = root.currentPick ? "" : root.draftCommand
                            Qt.callLater(function() { newLabel.forceActiveFocus() })
                          }
                        }
                      }

                      Column {
                        visible: root.adding
                        width: parent.width
                        spacing: Style.spacing.xs
                        FieldLabel { text: "Button name" }
                        TextField {
                          id: newLabel
                          width: parent.width
                          placeholderText: "e.g. Matrix"
                          foreground: Commons.Color.menu.text
                          Keys.onReturnPressed: root.addQuickPick(newLabel.text, newCommand.text)
                          Keys.onEnterPressed: root.addQuickPick(newLabel.text, newCommand.text)
                        }
                        FieldLabel { text: "Command it runs" }
                        TextField {
                          id: newCommand
                          width: parent.width
                          placeholderText: "e.g. cmatrix -b"
                          foreground: Commons.Color.menu.text
                          Keys.onReturnPressed: root.addQuickPick(newLabel.text, newCommand.text)
                          Keys.onEnterPressed: root.addQuickPick(newLabel.text, newCommand.text)
                        }
                        Row {
                          anchors.right: parent.right
                          spacing: Style.spacing.sm
                          Button {
                            text: "Cancel"
                            foreground: Commons.Color.menu.text
                            onClicked: root.adding = false
                          }
                          Button {
                            text: "Add"
                            bordered: true
                            enabled: newLabel.text.trim() !== "" && newCommand.text.trim() !== ""
                            foreground: Commons.Color.menu.text
                            onClicked: root.addQuickPick(newLabel.text, newCommand.text)
                          }
                        }
                      }
                    }

                    // -------------------------------------- appearance
                    Column {
                      width: parent.width
                      spacing: Style.spacing.sm
                      SectionTitle { text: "Appearance" }
                      FieldLabel { text: "Font size: " + Math.round(root.draftFontSize) }
                      Item {
                        width: parent.width
                        implicitHeight: fontSlider.implicitHeight
                        PanelSlider {
                          id: fontSlider
                          width: parent.width
                          value: root.draftFontSize
                          minimum: 8
                          maximum: 32
                          integer: true
                          fillColor: Commons.Color.menu.text
                          onMoved: function(v) { root.draftFontSize = v }
                          onReleased: function(v) { root.draftFontSize = v; root.commit() }
                        }
                        MouseArea {
                          anchors.fill: parent
                          acceptedButtons: Qt.NoButton
                          onWheel: function(w) {
                            flick.contentY = Math.max(0, Math.min(flick.contentHeight - flick.height, flick.contentY - w.angleDelta.y))
                            w.accepted = true
                          }
                        }
                      }
                      FieldLabel { text: "Background opacity: " + Math.round(root.draftOpacity * 100) + "%" }
                      Item {
                        width: parent.width
                        implicitHeight: opacitySlider.implicitHeight
                        PanelSlider {
                          id: opacitySlider
                          width: parent.width
                          value: root.draftOpacity
                          minimum: 0
                          maximum: 1
                          step: 0.05
                          fillColor: Commons.Color.menu.text
                          onMoved: function(v) { root.draftOpacity = v }
                          onReleased: function(v) { root.draftOpacity = v; root.commit() }
                        }
                        MouseArea {
                          anchors.fill: parent
                          acceptedButtons: Qt.NoButton
                          onWheel: function(w) {
                            flick.contentY = Math.max(0, Math.min(flick.contentHeight - flick.height, flick.contentY - w.angleDelta.y))
                            w.accepted = true
                          }
                        }
                      }
                      Toggle {
                        label: "Clickable terminal"
                        description: "Let clicks and scroll reach the TUI, e.g. btop."
                        checked: root.draftInteractive
                        foreground: Commons.Color.menu.text
                        width: parent.width
                        onClicked: { root.draftInteractive = !root.draftInteractive; root.commit() }
                      }
                    }

                    // ------------------------------------------ layout
                    Column {
                      width: parent.width
                      spacing: Style.spacing.sm
                      SectionTitle { text: "Layout" }
                      Row {
                        spacing: Style.spacing.sm
                        Repeater {
                          model: root.presetNames
                          Button {
                            required property var modelData
                            text: modelData.label
                            tooltipText: modelData.tip
                            bordered: true
                            selected: root.isGeometry(modelData.id)
                            foreground: Commons.Color.menu.text
                            onClicked: { root.applyGeometry(modelData.id); root.commit() }
                          }
                        }
                      }
                      FieldLabel {
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: "Or on the screen: drag a frame to move it, its corners to resize. Arrow keys nudge, Shift+arrows resize."
                      }
                    }
                  }
                }

                Row {
                  id: tabRow
                  // In from the panel's rounded corner; neighbours tuck their
                  // slants under each other, the selected tab in front.
                  x: Style.space(4)
                  spacing: -Style.space(8)
                  z: 1
                  readonly property real maxTab: (tabbedSection.width - Style.space(48)) / Math.max(1, root.draftTerminals.length) + Style.space(8)
                  Repeater {
                    model: root.draftTerminals.length
                    Tab {
                      required property int index
                      width: Math.min(implicitWidth, tabRow.maxTab)
                      text: root.tabLabel(index)
                      selected: index === root.selected
                      closable: root.draftTerminals.length > 1
                      fill: tabbedSection.panelFill
                      edge: tabbedSection.panelEdge
                      edgeWidth: tabbedSection.edge
                      onClicked: root.selectTerminal(index)
                      onCloseClicked: root.removeTerminal(index)
                    }
                  }
                  Item {
                    // Clear of the last tab's slant.
                    anchors.verticalCenter: parent.verticalCenter
                    width: newTabButton.width + Style.space(12)
                    height: newTabButton.height
                    Button {
                      id: newTabButton
                      x: Style.space(12)
                      text: "+"
                      enabled: root.draftTerminals.length < root.maxTerminals
                      tooltipText: "Add a terminal"
                      foreground: Commons.Color.menu.text
                      onClicked: root.addTerminal()
                    }
                  }
                }
              }

              // ------------------------------------------------- desktop
              Column {
                width: parent.width
                spacing: Style.spacing.sm
                SectionTitle { text: "Desktop" }

                // The wallpaper under the terminals; opens the stock picker.
                Rectangle {
                  id: wallpaperTile
                  readonly property real pad: Style.spacing.sm
                  width: parent.width
                  height: thumbFrame.height + 2 * pad
                  radius: Style.cornerRadius
                  color: tileMouse.containsMouse ? Qt.alpha(Commons.Color.menu.text, 0.08) : "transparent"
                  border.color: Qt.alpha(Commons.Color.menu.text, tileMouse.containsMouse ? 0.6 : 0.25)
                  border.width: Math.max(1, Style.space(1))

                  Rectangle {
                    id: thumbFrame
                    x: wallpaperTile.pad
                    anchors.verticalCenter: parent.verticalCenter
                    width: Style.space(112)
                    height: Math.round(width * 9 / 16)
                    color: Commons.Color.menu.background
                    clip: true
                    Image {
                      id: thumb
                      anchors.fill: parent
                      source: root.wallpaperPath !== "" ? "file://" + root.wallpaperPath + "?v=" + root.wallpaperRev : ""
                      sourceSize.width: 224
                      fillMode: Image.PreserveAspectCrop
                      asynchronous: true
                      cache: false
                    }
                    // Video wallpapers have no still to show.
                    FieldLabel {
                      anchors.centerIn: parent
                      visible: thumb.status !== Image.Ready
                      text: thumb.status === Image.Loading ? "…" : "No preview"
                    }
                  }
                  Column {
                    anchors.left: thumbFrame.right
                    anchors.leftMargin: Style.spacing.md
                    anchors.right: changeLabel.left
                    anchors.rightMargin: Style.spacing.sm
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Style.spacing.xs
                    SectionTitle { text: "Wallpaper" }
                    FieldLabel {
                      width: parent.width
                      elide: Text.ElideRight
                      text: root.wallpaperName
                    }
                  }
                  FieldLabel {
                    id: changeLabel
                    anchors.right: parent.right
                    anchors.rightMargin: Style.spacing.md
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Change ›"
                    color: tileMouse.containsMouse ? Commons.Color.menu.text : Commons.Color.muted
                  }
                  MouseArea {
                    id: tileMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: if (!bgSwitchProc.running) bgSwitchProc.running = true
                  }
                }

                Toggle {
                  label: "Pause when covered"
                  visible: root.depsOk
                  description: "Freeze the commands while windows, the lock screen or a sleeping display hide them. Saves power."
                  checked: root.draftPause
                  foreground: Commons.Color.menu.text
                  width: parent.width
                  onClicked: { root.draftPause = !root.draftPause; root.commit() }
                }
              }
            }
          }
        }
        // The card's outer border is the window edge: dragging any side
        // moves it.
        Item {
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: parent.top
          height: card.contentTopInset
          HoverHandler { cursorShape: Qt.SizeAllCursor }
          DragHandler {
            target: card
            xAxis.minimum: 0
            xAxis.maximum: editorArea.width - card.width
            yAxis.minimum: 0
            yAxis.maximum: editorArea.height - card.height
            onActiveChanged: if (active) card.dragged = true
          }
        }
        Item {
          anchors.left: parent.left
          anchors.top: parent.top
          anchors.topMargin: card.contentTopInset
          anchors.bottom: parent.bottom
          width: Style.space(12)
          HoverHandler { cursorShape: Qt.SizeAllCursor }
          DragHandler {
            target: card
            xAxis.minimum: 0
            xAxis.maximum: editorArea.width - card.width
            yAxis.minimum: 0
            yAxis.maximum: editorArea.height - card.height
            onActiveChanged: if (active) card.dragged = true
          }
        }
        Item {
          anchors.right: parent.right
          anchors.top: parent.top
          anchors.topMargin: card.contentTopInset
          anchors.bottom: parent.bottom
          width: Style.space(12)
          HoverHandler { cursorShape: Qt.SizeAllCursor }
          DragHandler {
            target: card
            xAxis.minimum: 0
            xAxis.maximum: editorArea.width - card.width
            yAxis.minimum: 0
            yAxis.maximum: editorArea.height - card.height
            onActiveChanged: if (active) card.dragged = true
          }
        }
        Item {
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.bottom: parent.bottom
          height: Style.space(12)
          HoverHandler { cursorShape: Qt.SizeAllCursor }
          DragHandler {
            target: card
            xAxis.minimum: 0
            xAxis.maximum: editorArea.width - card.width
            yAxis.minimum: 0
            yAxis.maximum: editorArea.height - card.height
            onActiveChanged: if (active) card.dragged = true
          }
        }
      }
    }
  }
}
