# INTERCOM

A memo and reminder station for the Arduino UNO Q, with a high-school intercom voice.

Lean in to the mic and talk. INTERCOM records into the next free slot on the Modulino Buttons (that slot flashes while it records), and stops after a 10-second pause. Then, on the board and without internet, it:

1. transcribes the memo (Whisper, through the `transcriber` brick),
2. works out what you asked for: a reminder, a list, a title, a summary, urgency,
3. tidies the words with the local LLM (`arduino:llm` brick, Qwen 0.8B),
4. prints it on the CSN-A2 thermal printer with the date and time.

The memo stays in its slot:

| on a slot | does |
|---|---|
| **tap** | play it back over the "school PA" (radio, intercom, megaphone…) |
| **hold** | print it again |
| **3 taps** | clear the slot (the recording stays in the archive) |
| **2 taps** | play it back clean, without the effect |
| press an **empty** slot | record into that slot now: it starts as you press. Let go straight away and it records until you pause (or tap it again) |
| hold an **empty** slot while you talk | push to talk: letting go ends the memo |

**Muting the mic.** Press the Knob, or the **listening** button at the top of the web UI, to mute the mic. The Pixels glow dim red and the web UI says "mic muted". While it's muted the mic stays open, but **nothing it picks up is used**: the audio is thrown away as it's read. It isn't recorded, buffered (not even the second or so kept from before a memo starts), measured or passed on, so the web UI's meter shows nothing either. Muting also drops whatever was buffered from just before. Press again to unmute.

The one exception is a slot you press. Pressing an empty slot records even with the mic muted: the Pixels show your voice while it records and go back to dim red after. It also stops anything playing, so the speaker doesn't end up in the memo.

The **summary slip** lists every slot with its reminder, then the queue, then any reminders for memos that are in neither. Short notes and lists print in full. A note longer than about two lines prints a one-sentence summary, marked with a small box of three lines under its slot number: the local LLM writes it in the background once the memo has printed and the device is idle, so the slip never waits for it. Hold that slot to print the whole note.

Holding a slot or the Knob fills a gold bar along the Pixels, so you can see the print coming; let go before it's full and nothing prints.

**Slot names** (Settings → Slots) come in three styles, on the slips and in the web UI:

| Style | Looks like | |
|---|---|---|
| **Where the module sits** (default) | a 2×2 of small boards with one filled in, then the button's letter | the filled board is the module's place on the case: top left, top right, bottom left, bottom right |
| **Module number + letter** | 1A, 1B, 1C, 2A … 4C | the letter is the one printed beside the button |
| **Numbers** | 1 … 12 | in order, three per module |

Modules are numbered in the order they were plugged in (see below), so plug them in top left, top right, bottom left, bottom right. The log names slots 1A … 4C, or by number in the Numbers style. The icon only has room for four modules: a fifth and later are named 5A and so on.

**Slot order** (Settings → Slots) is **oldest first** by default: memos sit in the order you made them, the oldest in slot 1A and the newest last. Clear a slot and every memo after it moves along one slot, and a new memo goes after the last. Choose **Each memo stays in its slot** to keep memos where they were recorded instead; a new one then fills the first empty slot.

When every slot is full, what happens next is up to the **When every slot is full** setting (Settings → Slots):

* **Queue** (the default): new memos wait in a queue. Their receipts are marked QUEUED and say where they are in line. They also ask you to listen to a slot and triple-press it to delete it. Once a slot is cleared, the first memo in the queue moves in (with oldest first, after the last memo; it chimes and the slot flashes). The web UI lists the queue under the slots, and the agenda prints it.
* **Overwrite**: a new memo replaces the **oldest** memo (with oldest first, the rest move along and the new one goes last). The older memo isn't lost: it moves to the archive in the web UI, where you can download it or put it back in a slot.

## Things you can say

Commands are recognised by rules, so they always work, even with the LLM switched off. The LLM only rewords the note. Its reply is checked against what you said and thrown away if it invents anything.

| say | you get |
|---|---|
| "Remind me **at 3:30** to call mum" · "**in 20 minutes**" · "**tomorrow morning**" · "**on Friday at 6pm**" · "**later**" | an ALARM line with a bell on the receipt. At that time the bell rings, the slot flashes, and a tap plays it / a hold prints it |
| "Remind me **every weekday at 8**…" · "**every day**" · "**every Monday**" | a repeating reminder |
| "Set a **timer** for five minutes" | a timer |
| "**Make a list**: eggs, milk and bread" · "shopping list…" · "**to-do list**" · "**numbered**" | bullets, checkboxes or numbers |
| "**Title**: party plans…" · "**call it** garden jobs" | a heading on the note |
| "…**please summarise**" | an IN SHORT box |
| "**Urgent**…" · "it's **important**" | a hatched URGENT banner |
| "**print two copies**" · "**don't print** this" | copies / no print |
| "…**and read it back**" | it plays the memo straight away |
| phone numbers, email addresses | printed with a phone icon so they stand out |
| "…**scratch that**" · "**cancel that**" · "**never mind**" · "**let me start again**" · "**I take that back**" · "**from the top**" (also scrap, strike, delete, ignore, forget, disregard… that, and "I'll / let me scratch that") | only what you say after it is kept, on paper and when it plays back (the original recording is kept whole). It has to be said on its own, with a pause: "remind me to cancel that subscription" is left alone, and so is "I'll cancel that", which could be a task |
| "on Tuesday, **I mean** Wednesday" · "apples, **no**, pears" | the corrected word only; words you say twice while thinking ("make… make") once |

The web UI's **Try a phrase** box shows what the device makes of any sentence, receipt preview included.

## Hardware

* Arduino UNO Q
* USB speaker and USB microphone, on a powered USB-C hub. A mic you lean in to works best: the trigger is based on how loud and voiced you are compared with the room.
  The detector learns how loud background talk (radio, TV, a podcast, people nearby) has been over the last minute, and only starts a memo when you're clearly louder than that: 10 dB by default, "Louder than background talk by" in Settings → Listening. While recording, background talk counts as a pause, so a memo still ends 10 s after you stop. If a speaker right next to the device still starts memos, raise that setting or move the speaker away.
* Modulino **Buttons**: 3 slots each, chained on the Qwiic connector.
* CSN-A2 thermal printer (TTL, 9600 baud) on its own 5–9 V 2 A supply
* Optional: Modulino **Pixels** and Modulino **Knob**

### Which Modulinos

The Qwiic chain has room for about 6 modules. Every Buttons module gives 3 slots, so the question is what's worth a Buttons' place:

* **Pixels: yes.** They stay dark until someone speaks close to the mic, then show a level meter of the voice, green to amber to red like a mixing desk: dimmer while it's only listening, full brightness once it records. As soon as you pause, or the memo ends, the meter gives way to the pulse of what happens next. Each stage of the memo gets its own colour, as one pulse running steadily along the strip until the receipt is out: deep red while the speech model loads, amber while it transcribes, red-orange while the LLM tidies the note, and gold while it prints. Only a new recording interrupts it. Playback shows a warm-white EQ of what's playing, and a due reminder flashes orange. The web UI shows the same 8 lights live under the mic meter, and says in words what the device is doing (recording, transcribing memo #22, tidying it with the LLM, printing, playing).
* **Knob: nice to have.** Turn it for volume: the Pixels turn into a white level bar, it blips at the new volume once you stop, and it changes a memo that's already playing. Press it to mute the mic (a falling blip, and the Pixels glow dim red until you press it again; tapping an empty slot still records). Hold it for 1.2 s to print the summary slip: a gold bar fills the Pixels over the second half of the hold, and letting go while it's showing cancels, without muting. A second Knob sets the effect amount.
* **Matrix: no.** The UNO Q's own LED matrix already shows the meter and the recording dot.

Recommended: **4 Buttons (12 slots) + Pixels + Knob**, or 5 Buttons + Pixels.

Plug modules in **one at a time, in slot order**: the first one plugged in is module 1 (slots 1A–1C), the next module 2, and so on. Each new module gets its own address automatically. When the web UI asks, unplug it and plug it back in, then add the next one. "Renumber modules" in System starts over. With no Buttons at all there are 6 virtual slots in the web UI.

### Printer wiring

As in Birdbox, the printer runs from the MCU's Serial3, which is on the header's SCL/SDA pins:

| printer | UNO Q |
|---|---|
| RX (yellow) | **D21 / SCL**: MCU TX |
| TX (green) | D20 / SDA: MCU RX (only needed for paper-out status) |
| GND (black) | GND, shared with the printer's supply |
| VH / DTR | the printer's own 5–9 V 2 A supply, **not** the UNO Q's 5 V |

The Modulinos use the separate Qwiic connector (Wire1), so they don't clash with this.

**No solid black, so no brownouts:** a thermal head draws current for every dot it heats in a row, and a row that's black from edge to edge can pull enough to brown out the board. So nothing INTERCOM prints is solid: the header bar is a 25% diagonal hatch behind haloed text, rules are 2-dot dashes (half the dots), and every image passes through a last check before it's sent that turns any run of black longer than 4 mm into a 2×2 checker. The busiest row on a slip is now about half its dots, where the old black bar heated all 384.

## Enclosure

`enclosure/wall-v7/` is the current case, designed in SolidCraft (`intercom-v7.sc`, plus `intercom-v7-assembly.step` for other CAD tools). It hangs on a wall, or sits on a table on its stand. Every part is a 3MF laid flat on its print face:

| part | notes |
|---|---|
| `panel-slope` | speaker grille, "INTERCOM" and the button legend (– tap PLAY, — hold PRINT, – – – triple DELETE) |
| `panel-top` | the Wi-Fi QR code (the public demo hotspot), "SCAN FOR SETUP", and "MIC" under the mic's USB port |
| `panel-front` | the Modulino window, with lozenge-shaped Qwiic slots |
| `panel-bottom` | the paper exit and "PWR" by the power slot |
| `cheek-left`, `cheek-right`, `backplate`, `printer-frame` | the shell and the printer mount (the CSN-A2 hangs face down) |
| `nub-feet`, `paper-slide` | the table stand: four round feet, and a toothed slide that turns the paper out through the front |

The lettering is raised flush inside a shallow recess, so you can colour it in with a Sharpie. The stand fixes to the case's own screw bosses with M3 countersunk screws, 22–26 mm long (25 mm is best). A screwdriver with a 20 mm shank reaches them through the feet. The generators that built the stand and the signage are next to the design (`intercom-v7-stand-gen.py`, `intercom-v7-signage-gen.py`).

To emboss your own hotspot's QR code instead of the demo one, put your SSID and password in `tools/wifi.local.env` and run `tools/qr_emboss.py`. Its output goes to a `local/` folder, which git ignores.

Earlier designs (`intercom/`, `wall/`, `wall-v4` … `wall-v6`) are kept for reference.

## Install

1. **Get the board online once.** Speech and LLM models (~300 MB) and Python packages download on the first start. After that it all works offline.

   ```bash
   adb shell nmcli device wifi connect "<your wifi>" --ask
   ```

2. **Copy the app** to the board and start it (or open it in App Lab):

   ```bash
   adb push . /home/arduino/ArduinoApps/intercom
   ```

   ```bash
   adb shell arduino-app-cli app start /home/arduino/ArduinoApps/intercom
   ```

   The first start takes a few minutes. The web UI's System panel shows when Whisper and the LLM are ready.

3. **Optional: the captive-portal hotspot.** On the board, in the app folder, as root:

   ```bash
   sudo ./host/setup.sh --hotspot-on
   ```

   This creates a Wi-Fi hotspot (from `tools/wifi.local.env`, or else the public demo credentials in `tools/wifi.env`). Phones that join set the board's clock and are sent straight to the settings page. It also installs a small root helper that lets the web UI set the board's clock from your phone, turn the hotspot on and off, and join Wi-Fi networks. `sudo ./host/setup.sh --uninstall` removes it all.

   The hotspot and a normal Wi-Fi connection run **at the same time**, so the board keeps its internet (and the internet's time) with the hotspot on. The UNO Q's Wi-Fi chip (a WCN3990) can run an access point beside its normal connection on a second, virtual interface, `ap0`, and the helper creates it (`host/wifi_iface.py`, no extra packages). Phones on the hotspot reach the board, not the internet.

   **Which networks work with the hotspot on.** The hotspot is always on 2.4 GHz, channel 6: the chip won't start an access point on 5 GHz. The board's own connection can be on either band, because the chip runs two channels at once (its one radio takes turns between them, so each side is a little slower):

   | Board's Wi-Fi | With the hotspot on |
   |---|---|
   | 5 GHz, any channel | works (tested) |
   | 2.4 GHz, channel 6 | works and shares the hotspot's channel, so nothing takes turns (expected; not yet tested) |
   | 2.4 GHz, another channel | works, taking turns like 5 GHz (expected; not yet tested) |
   | none | the hotspot works on its own; the board keeps looking for saved networks now and then, which can make the hotspot blip | `sudo intercom-portal on|off|status` controls it from a shell.

## Offline time

Reminders need the right time, and the board has no battery-backed clock. Offline, it gets the time from phones:

* **Any phone that joins the hotspot.** Phones check for a sign-in page when they join a network. The captive portal's page sends the phone's time and time zone before it opens the web UI. iPhones open it by themselves; Android shows "Sign in to network".
* **Any phone that opens the web UI**, on any network.

With the host helper installed this sets the board's clock. Without it the app keeps its own correction, which lasts until the next reboot. After a power cut the board comes back to the time it saved each minute (systemd-timesyncd does this), so it's behind by however long it was off. Until a phone or the internet sets it again, the web UI says the time may be behind.

## Web UI

### Opening it

The web UI runs on **port 7000**. With the host helper installed (step 3 of [Install](#install)) port 80 opens it too, so a plain address is enough:

| Where you are | Type in the browser |
|---|---|
| on the same network as the board | `http://intercom.local`, or the board's IP alone, e.g. `http://192.168.1.50` |
| on the board's hotspot | nothing: the phone's "sign in to network" page opens it. Or `http://10.42.0.1` |
| without the host helper | the port as well: `http://intercom.local:7000` or `http://<board's IP>:7000` |

* `intercom` is the board's name, the one you gave it when you set it up in App Lab. If you called it something else, use `http://<that name>.local`.
* `.local` names work on Macs, iPhones, Windows 10 and later, Linux and most Android phones. Where one doesn't, use the IP: your router's list of devices has it.
* Opening any of these sets the board's clock from your phone or computer on the way (see [Offline time](#offline-time)).

### What's on it

Top to bottom, the everyday things first:

1. **Now**: what the device is doing (the Pixels live, in colour and in words), the mic meter, mute the mic, stop a sound, and the volume (it follows the Knob).
2. **Slots**: laid out by module, with what's in each and when its reminder is due, plus the queue when every slot is full. Click one to open the memo under the slots: receipt preview, play on the device or in the browser, print, edit the note, list, title, summary or reminder time. Under "What it heard", fix the transcript or transcribe it again. Clear and delete sit apart at the bottom.
3. **Archive**: the 8 newest recordings (show all for the rest), including replaced and cleared ones, put one back in a slot, add a recording from your phone, or download everything as a zip.
4. **Settings**, in groups: Sound, Listening, Printing, Reminders, Slots, Notes, Device. Each shows its everyday settings, with the fine tuning folded under "More". The tests sit with their group (chime and effect under Sound, test print and summary under Printing, bell under Reminders).
5. **Try a phrase** (folded): what the device would make of any sentence, receipt preview included.
6. **System**: mic, speaker, printer, models, modules, clock, Wi-Fi, and an activity log.

**Play each new memo back** (Settings → Sound, off by default) plays every memo straight after the saved chime, while its receipt prints. It plays the recording with the ums and long pauses cut, if that's on. To do it for just one memo, say "announce it" in that memo.

## Layout

```
app.yaml                 bricks: web_ui, llm, transcriber (custom)
bricks/transcriber/      faster-whisper on the CPU (arduino:asr needs the Ventuno Q NPU)
sketch/sketch.ino        Modulino chain with auto-addressing, slot LED animations,
                         Pixels, LED matrix, thermal printer UART
python/main.py           glue: gestures, memo pipeline, alarms, web API
python/listener.py       rolling buffer, proximity/voice trigger, end-of-memo pause
python/parse.py          reminders, repeats, lists, titles, commands (rules)
python/tidy.py           LLM prompts + grounding check + rule fallbacks
python/receipts.py       1-bit receipt layout (384 dots)
python/printer.py        ESC/POS raster → Bridge → MCU UART (from Birdbox)
python/fx.py             intercom/radio/walkie/megaphone/telephone + chimes and bell
python/player.py         USB speaker playback, mic muted while it plays
python/store.py, clock.py, settings.py, hostlink.py
host/                    hotspot + captive portal + clock helper (root, outside App Lab)
assets/                  the web UI (works offline: Socket.IO and fonts are local)
```

Memos are kept in `data/` inside the app (`memos/*.json`, `audio/*.wav`). Clearing a slot keeps the audio unless "Triple press keeps the recording" is switched off.

## Licence

INTERCOM is released under the [Mozilla Public License 2.0](LICENSE).

Bundled third-party files keep their own licences: the DejaVu fonts in `assets/fonts/` (see `LICENSE-DejaVu.txt`) and Socket.IO in `assets/libs/` (MIT).
