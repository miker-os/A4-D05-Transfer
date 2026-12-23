# A4-D05 Transfer

**v0.1.0-alpha.2** · [Changelog](CHANGELOG.md)

A keyboard-driven desktop converter for Roland D‑05/D‑50 patches and
Analog Four MKI projects. Use the D‑05 firmware mod on the Analog Four
to recall converted Sounds from its Pool.

![A4-D05 Transfer terminal showing the patch library, Sound grid, Pocket, and the Analog Four Sound Pool destination](images/a4-d05-transfer.png)

## Run

Use Python 3.14 and a UTF-8 terminal with at least 200 columns and 60 rows.
Open `Launch.command` or run `./Launch.command`. Set `PYTHON` to choose
the interpreter. The equivalent module command is `python3 -m a4_d05_transfer`.
Run `./Launch.command --version` to check the release.

- Put Roland `.syx` dumps in `D05_IN` and A4 project archives in `A4_IN`.
- For `.afprj` export, install the system LZ4 shared library. On macOS,
  Homebrew provides it with `brew install lz4`. The app bundles the archive
  reader and the CLEAN project template.
- For USB MIDI, install the MIDI backend in the launcher’s Python
  environment with `python3 -m pip install -r requirements-midi.txt`.

## Main controls

| Key | Action |
| --- | --- |
| L | Cycle LIBRARY, FILE, and ALL PATCHES |
| S / K / D | Focus D-05 SOUND, POCKET, or the current destination |
| M | Choose the destination mode |
| ? | Show keyboard and navigation help |
| / / F / T | Search, filter by tag, or edit the current patch’s tags |
| Shift+arrows / Space | Highlight a range and apply the selection |
| B | Move or return Pool Sounds, or export checked Pocket Sounds in .SYX FILE |
| W / U | Return checked Pool Sounds to Pocket or undo the latest Pocket move |
| ] / R | Play the highlighted Sound or choose its preview route |
| E | Preview .AFPRJ export |
| Q | Quit |

In **DESTINATION**, choose **.SYX FILE** to export one Sound with **SAVE SOUND** or one numbered file per checked Pocket Sound with **B**,
**.AFPRJ FILE** to export a project, or **ANALOG FOUR** to read the saved
project’s Pool and send one Sound after COMMIT. Confirm ANALOG FOUR to focus **READ A4**. The native Sound transfer
uses [A4-D05 Mod `v0.1.0-alpha`](https://github.com/miker-os/A4-D05_mod/releases/tag/v0.1.0-alpha). Select the saved slot of the project currently
loaded on the A4. Keep that project loaded and avoid editing the Pool during
the transfer. Save the project on the A4 to persist it. READ A4 and COMMIT
are next to each other below the MODE divider.

**R** opens the preview route picker. Choose Roland USB, Silent A4 audition,
A4 MIDI OUT, or the default combined USB route. **]** plays the highlighted
Sound through that route. A4 MIDI OUT uses TransferPreview build
`58014242d391` and a cable from A4 MIDI OUT to D-05 MIDI IN. The A4 ACK
confirms acceptance and queuing. Verify receipt on the Roland separately.

In ALL PATCHES, SEARCH matches patch names and full catalogue ROM names.
Results follow the tag filter and retain Roland slot order. Each numbered
Pocket .syx is an independent Sound for Pool 001.

For optional catalogue matching, supply your own `vendor/roland_d50_aggregated_patches.csv`.
The bundled `d50_patch_tag_index.json` supplies candidate tags for matching Roland patches.
Add `.syx` files to `D05_IN` and launch the app or press F5 to reload.
Use `--tag-index PATH` to choose another index. Unmatched patches and conflicting
matches can be tagged manually. Imported banks, projects, and saved tag reviews stay local.


## License

Mike’s A4-D05 Transfer code and documentation, including the vendored Python
helpers, are available under the [MIT License](LICENSE). This notice covers
the source code and documentation.
