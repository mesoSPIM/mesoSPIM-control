# Checking the Volume Viewer on the microscope PC

Everything in this branch was built and tested on a Linux machine without a
graphics card. This page is the starting point for the part that can only be
checked on the Windows PC of the microscope. Demo mode is enough for all of
it: no laser has to be on and no sample has to be in.

It takes about an hour. You can go through it yourself with
`docs/source/volume_viewer.rst` (the section "Checks that need the microscope
PC"), or let a Claude Code session on that PC do the work and guide you
through the parts that need your hands. The prompt for that is at the bottom
of this page.

## What you need

- The microscope PC, with mesoSPIM's usual Python environment.
- This branch: `data-viewer-py312` of `thomdehoog/mesoSPIM-control`
  (pull request 9 of that fork).
- A folder with a few GB free for test data. Nothing is written to your own
  acquisitions.

## The four parts

1. **The automatic tests** (about 15 minutes, nobody has to watch).
   They include the tests that open the real viewer window.
2. **The rehearsal** (about 5 minutes, leave the window alone while it runs).
   One command opens the Volume Viewer on the PC's own screen and graphics card
   and goes through twelve steps an operator would. It writes
   `volume_viewer_rehearsal.txt` with PASS or FAIL for each step, how long a
   frame takes on this PC, and how much memory the viewer chose.
3. **What the viewer chose for memory.** mesoSPIM's log has lines that begin
   with `The Volume Viewer keeps`. They should name the PC's real graphics card.
4. **The checks by hand** in mesoSPIM's demo mode, numbered in
   `docs/source/volume_viewer.rst`. These are the ones a script cannot do: a
   real Stop, the writer's page in the file-naming wizard, rows run one at a
   time, a time lapse, a writer process ended on purpose.

## What matters most

These are the things that could not be tried on Linux at all. If time is
short, do these first.

- **An acquisition with `MP_OME_Zarr_Writer` starts and is saved**
  (check 16). mesoSPIM now checks before every run whether a file path would
  be too long for Windows, and that check only runs on Windows.
- **The memory the viewer chose** (part 3). If the viewer misbehaves with the
  larger limits, this line in the configuration file brings the old ones back:
  `volume_viewer = {'gpu_memory_MB': 1000, 'system_memory_MB': 2000}`.
- **A time lapse of three time points with the viewer open.** The tiles of the
  first time point must stay on the picture, without a flicker, while the
  others are acquired, and the T slider must grow to three.
- **How it moves** with a large acquisition on a real graphics card: the
  frame times in the rehearsal's report.
- **A run saved as TIFF and one as HDF5**, opened in the viewer: do
  neighbouring tiles lie where they should?
- **The three modes against mesoSPIM itself.** One command starts mesoSPIM in
  demo mode, does a snap, Live, a run and a time lapse, and prints which mode
  the viewer is in after each:
  `python -m mesoSPIM.test.mesospim_viewer.demo_mode_check <a folder to save into>`.
  It passed on Linux and on the benchtop mesoSPIM's Windows PC. What to expect
  is at the top of that file.
- **The box and the outlines in 3D** (check 18). They were built and tested
  in a current browser that draws 3D without a graphics card. On the PC, see
  that they are there in the real window, that the blue outline follows the
  tile being acquired, and that turning the picture stays smooth.

## Preview: the checks on the microscope itself

Preview is the picture the viewer builds while mesoSPIM's Live is on. Everything
that a script can check without a microscope has been checked: in the tests, in
the rehearsal (its step "A preview is painted while a pretend stage is driven in
Live"), and against mesoSPIM in demo mode (`demo_mode_check.py`). What is left
needs the real camera, the real stage and a sample, and somebody who looks.

Before you start:

- The configuration file needs a folder for the previews, on a fast local drive:
  `volume_viewer = {'preview_folder': 'D:/mesoSPIM_previews'}`. Without it
  Preview is dimmed on the viewer's switch, and pointing at it says why.
- Put a sample in that you know: something with a clear shape, a few
  millimetres across. Use a low laser power. These checks need the laser on in
  Live, as any look at a sample does; nothing here asks for more light than
  that.
- Open the Volume Viewer (View > Open Volume Viewer) before you press Live.

Do them in this order. The first one decides whether the rest is worth doing.

1. **The Live frame rate, with the viewer closed and open.** This is the gate:
   the viewer must not slow Live down.
   - Close the Volume Viewer. Press Live, wait a minute without touching
     anything, stop Live. mesoSPIM's log now has a line
     `Camera: Finished Live Mode: Framerate: ...`. Note the number.
   - Open the Volume Viewer. Do the same again, with the same exposure time, and
     once more while you drive the stage slowly through the sample.
   - The three numbers should agree to within a few per cent. If the rate is
     lower with the viewer open, stop here and report the three numbers, the
     camera and its frame size.
2. **The camera's frame is where the stage is.** Press Live. The window goes to
   Preview. The camera's frame appears with a blue outline, the green badge reads
   the stage position as mesoSPIM's own window shows it, and the picture is the
   one in the camera window, the same way up.
3. **Driving paints a picture.** Step through the depth with the Z buttons, a
   few hundred micrometres, resting a moment at each step. Switch to 3D: the
   planes you passed are there as a volume. Move sideways by about half a frame
   and step through the depth again: the second block lies beside the first, and
   what they share fits together.
4. **A preview and an acquisition of the same place coincide.** This is the check
   that matters most after the frame rate. Without moving the sample, make an
   acquisition table of one tile around the place you have just previewed and
   look at it in Preview: its outline (dashed in 2D) should surround what you
   see. Run it. In Saved, the acquired tile should show the same structures at
   the same positions and depths as the preview did, to within one voxel of the
   preview (the grid of the preview: "Keep a plane every" in depth, and the
   camera's pixel times "Detail" across). Note any shift, with its direction.
5. **A fast move leaves a gap, not a smear.** In Live, drive the stage quickly
   across the sample with the joystick, without stopping. Frames taken on the way
   must not be kept: where you did not stop there is nothing, and where you
   stopped the picture is in the right place. A frame that is kept in the wrong
   place is a fault; a gap is not.
6. **A change of zoom keeps the place.** In Live, change the zoom. While it
   changes nothing is kept. Afterwards the camera's frame covers a smaller (or
   larger) area around the same place, and what was painted before stays where it
   was. Structures seen at both zooms should lie on top of each other.
7. **Two lasers are two channels.** In Live, switch to another laser. A second
   row appears under *Channels* with its own colour, the word **now** moves to
   it, and what the first laser painted stays as it was.
8. **A rotation begins a new preview.** In Live, rotate the sample. A new, empty
   preview begins (a new entry marked **Now** in the *Previews* list). The one
   from before is still in the list and can be looked at with a click. The same
   should happen when you zero a stage axis.
9. **Stopping and starting Live.** Stop Live: the preview stays on screen, and
   **Follow camera** goes. Press Live again: a new, empty preview begins.
10. **A run takes over.** With a preview on screen, start an acquisition. The
    window goes to Acquiring and shows the run. When it has ended the window is
    in Saved. Choose Preview on the switch: the preview from before the run is
    still there.
11. **Previews survive a restart.** Close mesoSPIM with File > Exit. Look into
    the preview folder: one folder for each preview, named by its start time,
    with `preview.json` and one `.zarr` folder for each laser. Rename one of
    these folders and name it back: Windows allows that only if no file in it is
    still open. Start mesoSPIM again, open the viewer, choose Preview: the
    earlier previews are listed, and a click shows one.
12. **The disk limit.** In the *Previews* box press **Change** and set the limit
    to 1 GB. Make a few previews until the list takes more than that: the oldest
    one must disappear from the list and from the folder, and the one being made
    must stay. Then explore until the preview being made reaches the limit by
    itself: it must stop adding and say so on the picture, in a sentence, while
    the camera's frame is still shown. Set the limit back afterwards.
13. **A folder that cannot be written.** Close mesoSPIM, name a folder in
    `preview_folder` that does not exist on a drive that does not exist (`Q:/`),
    start mesoSPIM and press Live: Preview must show the camera's frame, keep
    nothing, and say why on the picture. Put the real folder back.
14. **How it feels, and for how long.** Leave Live on for half an hour while you
    work normally. The picture should stay as quick as at the start. Look at the
    memory of `python.exe` and of `QtWebEngineProcess.exe` in the Task Manager at
    the start and at the end. In a rehearsal on the benchtop PC both rose slowly,
    by a few megabytes a minute, without a clear cause; note what you see.

What to send back: the three frame rates of check 1, the shift of check 4 if
there is one, the memory figures of check 14, and for every check that failed
what you did and what you saw, with mesoSPIM's log of that session.

## A prompt for a Claude Code session on the microscope PC

Start Claude Code in the folder that holds this repository and paste the
text below. Change the two lines marked with `<...>` first.

```text
You are on the Windows PC of a mesoSPIM light-sheet microscope. Please help me
check the Volume Viewer of mesoSPIM-control on this PC. It was developed and
tested on Linux only, so this is the first time the latest work runs on
Windows. I am a microscopist, not a software engineer: explain what you do in
plain sentences, and tell me clearly when you need me to click something.

Where things are
- Repository: this folder. Branch to test: data-viewer-py312 of
  thomdehoog/mesoSPIM-control (pull request 9 of that fork).
- Python environment of mesoSPIM: <name of the conda environment, or the path to python.exe>
- A folder you may fill with test data: <for example D:\viewer_check>
- Read first: mesoSPIM/test/mesospim_viewer/WINDOWS_CHECK.md, then the section
  "Checks that need the microscope PC" in docs/source/volume_viewer.rst. Follow
  the commands given there.

What to do, in this order
1. Fetch the branch and check it out. Tell me the commit you are testing.
   Do not change mesoSPIM's configuration files.
2. Run the automatic tests as the documentation describes, with the Qt window
   tests switched on (MESOSPIM_VIEWER_QT_TESTS=1). Install pytest,
   pytest-timeout and playwright into the environment if they are missing.
   If a test fails, run it once more on its own before judging it: one test
   measures timing and can fail on a busy PC.
3. Run the rehearsal: python -m mesoSPIM.test.mesospim_viewer.rehearsal
   Tell me beforehand that a window will open and that I should leave it
   alone. Afterwards read volume_viewer_rehearsal.txt and summarise it: which
   steps passed, the frame times, the graphics card it found and the memory
   limits the viewer chose.
4. Start mesoSPIM in demo mode (python mesoSPIM/mesoSPIM_Control.py -D), or
   ask me to. Then guide me through the numbered checks by hand in
   docs/source/volume_viewer.rst, one at a time. For each, tell me exactly what
   to click and what I should see, wait for my answer, and note the result.
   Begin with the ones listed under "What matters most" in WINDOWS_CHECK.md.
   After each run, look in mesoSPIM's newest log file for errors, above all
   FileNotFoundError, PermissionError and KeyError, and for the lines that
   begin with "The Volume Viewer keeps".

Rules
- Do not push anything, and do not open or change any pull request. The public
  pull request mesoSPIM/mesoSPIM-control#117 must not be touched.
- Do not change code on your own. If something fails, find out why, show me
  the evidence (the test output or the log lines) and propose a fix. Wait for
  my answer before you change a file.
- Do not delete anything outside the test-data folder named above.
- Never switch a laser on or move real hardware. Demo mode only.

What I want at the end
A file windows_check_report.md in the repository folder with: the commit
tested, the PC (Windows version, graphics card, memory), the result of the
automatic tests, the rehearsal's report in full, the result of every check by
hand, every error found with its log lines, and your judgement of what has to
be fixed before this work can go to the public pull request.
```

Send `windows_check_report.md` and `volume_viewer_rehearsal.txt` back to the
session that develops this branch. Both are plain text.
