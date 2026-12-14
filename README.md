# Terminal Wallpaper Plugin for Omarchy

Run a terminal wallpaper on top of your existing desktop wallpaper. Double-click the wallpaper to configure the terminal output. 

## Features

- **Double-click to configure**
- **Terminal color palette and backgrounds hot-swap with theme switch**
- **Terminal output overlays onto theme wallpaper** 
- **Multiple terminals**: one tab each, every one with its own command, layout and look
- **Quick picks**: one-click commands, add or remove your own
- **Edit on screen**: drag to move, corners to resize
- **Centred output**: programs that draw in the corner, like fastfetch and donut, sit in the middle
- **Pauses when hidden**: behind windows, fullscreen apps, the lock screen, or a sleeping display (can be switched off)

![donut](/examples/donut.gif)

![fastfetch](/examples/fastfetch.png)


## Install

The terminal needs `vte3` and `gtk-layer-shell`, which Omarchy doesn't ship:

```sh
omarchy pkg add vte3 gtk-layer-shell
```
```sh
omarchy plugin add https://github.com/knappkevin/terminal-wallpaper.git --enable
```

## [Example Pictures Here](/examples)

## Example Commands

Omarchy screensaver overlay
```sh
while true; do ttfx -i ~/.config/omarchy/branding/screensaver.txt --frame-rate 40 --canvas-width 0 --canvas-height 0 --reuse-canvas --anchor-canvas c --anchor-text c --random-effect --no-eol --no-restore-cursor; done
```

Know the risks of downloading from aur
```sh
fastfetch                       # larp
btop                            # system monitor TUI
journalctl -f -n 40 --no-pager -o short   # live log
cmatrix                         # matrix rain
donut                           # from aur donut.c
asciiquarium --transparent      # from aur asciiquarium-git
cbonsai -li                     # from aur cbonsai
game of life                    # from idk

```

## Runtime IPC

```sh
omarchy-shell terminal-wallpaper open         # open config menu
omarchy-shell terminal-wallpaper openTerminal 1   # open it on the second terminal's tab
omarchy-shell terminal-wallpaper close
omarchy-shell terminal-wallpaper toggle
omarchy-shell terminal-wallpaper refresh      # re-apply settings
omarchy-shell terminal-wallpaper setCommand 'fastfetch'   # fill in the first terminal's command; press Run to apply
```

## Remove

```sh
omarchy plugin remove knappkevin.terminal-wallpaper
```
