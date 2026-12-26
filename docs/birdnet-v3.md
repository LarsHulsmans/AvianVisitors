# Trying BirdNET+ V3.0 on the station

The station runs BirdNET 2.4 by default. This branch adds BirdNET+ V3.0 (the
November 2026 release, about twice the average precision of 2.4 on the WABAD
soundscapes) as a model you can switch to and back from.

**Untested on a Pi.** It runs and passes its tests on a Mac. Whether the
TFLite runtime on the station can load the model, and whether a Pi keeps up
with it, has to be checked on the station itself (step 4).

## What changes and what does not

V3.0 has 11,725 classes, many under newer scientific names (the Jackdaw is
*Coloeus monedula*, the Wren *Nannus troglodytes*). To keep the language files,
the species range filter, the illustrations and the existing history working,
the model reports under the BirdNET 2.4 names:

- Every V3.0 class is paired with the 2.4 label of the same species
  (`model/BirdNET_GLOBAL_12K_V3.0_Model_FP16_Classes.txt`, built by
  `scripts/build_birdnet_v3_classes.py`). 6,478 of the 6,522 labels have a pair.
- Classes without a pair are dropped: insects, mammals, frogs, and bird species
  that are new in V3.0. The station reports the same set of species as before.
- 44 labels of BirdNET 2.4 can no longer be detected, mostly species that have
  since been merged into another. In Europe these are the Lesser and Arctic
  Redpoll.
- The species range model, the include, exclude and whitelist lists, and the
  privacy filter work as before.

Scores are not comparable between the two models. The confidence cutoff that
suited BirdNET 2.4 is a starting point, not a calibrated value, for V3.0.

## Switching

On the station, with this branch checked out in `~/BirdNET-Pi`:

1. Check that automatic updates are off, or the weekly update may move the
   station back to its usual branch:

   ```bash
   grep AUTOMATIC_UPDATE /etc/birdnet/birdnet.conf
   ```

2. Download the model (172 MB, checked against its checksum):

   ```bash
   ~/BirdNET-Pi/scripts/install_birdnet_v3.sh
   ```

3. Select it and restart the analysis:

   ```bash
   sudo sed -i 's/^MODEL=.*/MODEL=BirdNET_GLOBAL_12K_V3.0_Model_FP16/' /etc/birdnet/birdnet.conf
   sudo systemctl restart birdnet_analysis
   ```

4. Watch the log for a few minutes:

   ```bash
   journalctl -fu birdnet_analysis
   ```

   The model must load without an error, and each 15-second recording must be
   analysed in well under 15 seconds, or the station falls behind.

## Switching back

```bash
sudo sed -i 's/^MODEL=.*/MODEL=BirdNET_GLOBAL_6K_V2.4_Model_FP16/' /etc/birdnet/birdnet.conf
sudo systemctl restart birdnet_analysis
```

Detections made with either model stay in the database. The `detections` table
does not record which model made a row, so note the times of the switch if you
want to compare the two periods.

## Running both models side by side

Instead of switching, the station can keep BirdNET 2.4 in charge and let V3.0
listen along. Nothing the station reports, shows or uploads changes; the
second model's results go to a separate database.

```bash
~/BirdNET-Pi/scripts/install_birdnet_v3.sh
echo 'SHADOW_MODEL=BirdNET_GLOBAL_12K_V3.0_Model_FP16' | sudo tee -a /etc/birdnet/birdnet.conf
sudo systemctl restart birdnet_analysis
```

Each recording is then scored by both models, and every species either one
scores at 0.25 or higher is stored in `~/BirdSongs/Shadow/compare.db`. A clip
is kept in `~/BirdSongs/Shadow/clips` for each window where a model scores 0.5
or higher and the station saved no clip of its own, up to 2 GB.

The comparison is at **menu → model test** (station admins only), or directly
at `/avian/api/birdnet-api.php?action=model-compare`. It shows, for cutoffs you
choose per model, how often both report a species and how often only one does,
per species and per day, with the clips of the disagreements to listen to.
Marking those clips right or wrong is what turns the comparison into a verdict:
neither model can grade itself. The marks are kept in the browser you use.

### Looking at the website through the second model

Once the comparison has data, station admins get a small switch next to the
time picker: **2.4 | 3.0**. Choosing 3.0 reloads the website with what V3.0
heard: the collage, the stats and the atlas then come from the comparison
database instead of the station's detections. Choosing 2.4 switches back.

- The choice is kept in the browser you make it in. Every other visitor, the
  frame and BirdWeather keep getting the station's own model.
- A V3.0 candidate counts as a detection from the station's `CONFIDENCE` up.
  To give V3.0 a cutoff of its own, add for example `SHADOW_CONFIDENCE=0.65`
  to `/etc/birdnet/birdnet.conf`; it applies to the next page load.
- The history starts when the comparison did, so totals and the atlas are
  smaller than the station's.
- A detection has a recording to play when the station saved a clip of the
  same three seconds. The other clips are on the model test page.
- A listening period or saved view of the educators always shows the station's
  own detections.

To stop, remove the `SHADOW_MODEL` line and restart `birdnet_analysis`. The
database and clips stay until you delete `~/BirdSongs/Shadow`; the switch
stays with them.

A failure in the second model is logged and never stops the normal analysis.
On a Pi 4 the comparison adds about 6.5 seconds of work per 15-second
recording.
