# Terminal Wallpaper Plugin for Omarchy

Run a terminal wallpaper on top of your existing desktop wallpaper. Double-click the wallpaper to configure the terminal output. 

## Features

- **Double-click to configure**
- **Theme color palette matching**
- **Multiple terminals render at a time**
- **Save command presets**

![donut](/examples/donut.gif)

![Multiple terminals](/examples/multiple-terminals.png)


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

```sh
fastfetch                       # larp
btop                            # system monitor TUI
cmatrix                         # from aur cmatrix-git
donut                           # from aur donut.c
cava                            # audio visualizer
asciiquarium --transparent      # from aur asciiquarium-git
cbonsai -li                     # from aur cbonsai
journalctl -f -n 40 --no-pager -o short   # live log
game of life                    # from idk

```

## Runtime IPC (ignorable and unneeded)

```sh
omarchy-shell terminal-wallpaper open
omarchy-shell terminal-wallpaper close
omarchy-shell terminal-wallpaper toggle
omarchy-shell terminal-wallpaper refresh
```

## Uninstall Plugin

```sh
omarchy plugin remove knappkevin.terminal-wallpaper
```
