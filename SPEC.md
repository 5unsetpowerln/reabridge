# reabridge specification

What the plug-in and the Python library `reabridge` promise. It is the measure for telling a bug from
intended behaviour: code that breaks a promise is wrong, and a change that breaks one changes this
document first. How to use each function is in its docstring, and is not repeated here.

Each promise has an identifier and names the tests that check it. A promise marked **untested** is
kept by the code but checked by no test yet. Where the code does not keep a promise today, the
promise says so and the case is listed under [Known deviations](#10-known-deviations). What is not
promised is in [Not promised](#9-not-promised).

Tests are in `python/tests/test_project.py` (the library) and `python/tests/test_raw.py` (the plug-in),
and are run against both REAPER for Linux and REAPER for Windows.

## 1. Scope and conventions

- **S-1** The plug-in and the library work with REAPER 7.86 for Linux x86_64 and for Windows x64,
  built from the REAPER SDK pinned in `cmake/Dependencies.cmake`. The library needs Python 3.10 or
  later. *Checked by: the whole test suite, run against both.*
- **S-2** Positions and lengths are in quarter notes: those of items, render ranges and automation
  points from the start of the project, those of notes and controllers from the start of their item.
  They follow the project's own tempo map, also while a project of another tempo is in front.
  Two exceptions are in seconds: where an `Audio` starts in its file, and the second of sound added
  after the end of a render. `Tempo.bpm` is quarter notes per minute.
  *Checked by: `test_moves_items_at_any_tempo`,
  `test_notes_keep_their_places_when_a_project_of_another_tempo_is_in_front`.*
- **S-3** Volumes are in dB, and `-inf` (`SILENCE`) is no sound at all. Values written are from -150
  to 12 dB, or `-inf`. Parameters of effects, and their automation, are from 0 to 1 on one scale,
  the one REAPER calls normalized, which is not always a straight line over the parameter's range.
  Pan is from -1 (left) to 1 (right). Channels, MIDI channels included, count from 1.
  *Checked by: `test_changes_a_track`, `test_rejects_bad_changes_at_once`,
  `test_parameters_and_their_automation_have_one_scale`.*
- **S-4** Paths are absolute, and name files on the machine REAPER runs on, which may be another one
  than the program's. A path starting with `/` is one of Linux; one starting with a drive letter or
  `\\` is one of Windows, where letter case does not matter. Other spellings of a path stand for the
  same file. The library never opens such a file itself. *Checked by:
  `test_paths_are_understood_for_any_system`, `test_works_on_the_project_of_a_path_whatever_is_in_front`.*
- **S-5** A wrong type of argument raises `TypeError`, a value that cannot be right raises
  `ValueError`, and what REAPER cannot do, or a lost connection, raises `reabridge.Error`. Arguments
  are checked before anything is sent to REAPER, except where they can only be judged against what the
  project holds. *Checked by: `test_values_reaper_cannot_hold_cannot_be_made`,
  `test_rejects_bad_changes_at_once`, `test_reads_raise_no_error_but_their_own`. Not kept everywhere: see D-6.*

## 2. Connecting and projects

- **C-1** `connect()` gives the project in front at that moment. Its `path` is `None` until it is saved
  for the first time. *Checked by: `test_saves_a_project_that_has_no_file`.*
- **C-2** `connect(path)` gives the project of that file. When a tab holds it, that tab is used and
  stays where it is; otherwise the file is opened in a new tab, which comes to the front. A file that
  does not exist raises `Error` before any tab is opened, unless `create` is given, which makes it and
  its directories. *Checked by: `test_works_on_the_project_of_a_path_whatever_is_in_front`,
  `test_shows_items_added_behind_another_tab`, `test_works_in_a_reaper_apart_from_the_one_in_use`.*
- **C-3** With `create`, a file that exists is opened, not overwritten. **Untested.**
- **C-4** Leaving `async with connect(...)` closes the connection only. The project stays open, unsaved.
  **Untested.**
- **C-5** A `Project` is its file, not a tab. Every call finds the tab that holds the file, whichever
  is in front. Once no tab holds it, every call raises `Error` saying it is no longer open, and the
  file opened in its tab instead is never touched. When the file is opened again, the `Project` works
  again. *Checked by: `test_works_on_the_project_of_a_path_whatever_is_in_front`,
  `test_never_touches_the_file_that_replaced_the_project`.*
- **C-6** Once the connection is closed, every call raises `Error("the connection to REAPER is
  closed")`. *Checked by: `test_works_on_the_project_of_a_path_whatever_is_in_front`.*
- **C-7** `save()` writes the project to its file. `save(path)` writes it to a new file, which becomes
  the project's file, makes missing directories, and refuses with `Error` a file that exists and is
  not the project's own. A project without a file needs a path. *Checked by:
  `test_saves_a_project_that_has_no_file`, `test_shows_items_added_behind_another_tab`. Making the
  directories is untested.*
- **C-8** `undo()` and `redo()` take back or bring back the last step of the project's undo history,
  whoever made it, return its name, and return `None` when there is none. `redo()` refuses the step of
  a failed edit (E-4). They work on the project's
  own tab, whichever is in front. Effects hold the settings of that step afterwards. *Checked by:
  `test_an_edit_is_one_step_of_the_undo_history`, `test_works_on_the_project_of_a_path_whatever_is_in_front`,
  `test_parameters_taken_late_are_in_the_undo_history`. Returning `None` is untested.*
- **C-9** When a file cannot be opened or written, REAPER shows an error, and the call waits until
  someone closes it. **Untested.**
- **C-10** `launch(command)` starts a command line on the machine REAPER runs on, as REAPER's
  `ExecProcess` does, and returns without waiting for it to end. Whether the program could be started is
  not told. The program starts on the desktop of the REAPER connected to, so one that a REAPER apart on
  Windows starts is out of sight with it and can reach its windows. An empty command raises
  `ValueError`. *Checked by: `test_launches_a_program_on_the_machine_reaper_runs_on`. The desktop of a
  REAPER apart is untested.*

## 3. A REAPER apart

`connect(apart=True)`, `Project.apart()` and `Project.render()` start another REAPER on the machine REAPER
runs on.

- **A-1** It has the effects, settings and license of the REAPER connected to, on a copy of its
  settings. Without a path it gives a new project; with one, the file is opened in it only. Nothing it
  does changes the REAPER in use. *Checked by: `test_works_in_a_reaper_apart_from_the_one_in_use`.*
- **A-2** Its audio device runs, without sound, so that instruments behave as when played. It has no
  MIDI devices and no control surfaces. *Checked by: `test_works_in_a_reaper_apart_from_the_one_in_use`
  (the audio device). The devices left out are untested.*
- **A-3** It ends, without saving, about 2 seconds after the last connection to it closes, or 90 seconds
  after it started when nobody connected. Its settings and the copies it worked on are then deleted.
  *Checked by: `test_works_in_a_reaper_apart_from_the_one_in_use`, `test_renders_to_a_wav_file`.*
- **A-4** Its plug-in listens on a port from 20000 to 31999 on which nothing answered, on the address
  the first REAPER's plug-in listens on. When it cannot be reached within 90 seconds, the call raises
  `Error`. *Checked by: `test_a_reaper_apart_takes_a_port_nobody_answers_on`. Reaching it in time is
  untested.*
- **A-5** On Windows it runs on a desktop of its own, out of sight. When a window of it waits for an
  answer, and it has done next to nothing for a minute, it is ended, and the call raises `Error` with
  what the window says. It is not ended while it waits for its next call. *Checked by:
  `test_ends_a_hidden_reaper_only_when_it_waits_for_an_answer`.*
- **A-6** On Linux, a window that waits for an answer is in sight, and the call waits until someone
  answers it. **Untested.**
- **A-7** `Project.apart()` gives, for the block, a copy of the project as it is now, with what is not
  saved, in a REAPER apart. What is done in the copy does not change the project, and the project keeps its
  file, its undo history and whether it is saved. *Checked by:
  `test_opens_a_copy_of_a_project_in_a_reaper_apart`.*

## 4. Objects

- **O-1** A `Track`, `Item` or `Effect` stands for the same thing however the project changes: when
  others are added, moved or removed, and through undo and redo. *Checked by:
  `test_an_edit_is_one_step_of_the_undo_history`, `test_moves_tracks_and_folders`,
  `test_effects_keep_their_identity`, `test_freezes_and_unfreezes_tracks`,
  `test_handles_follow_their_objects_through_undo_and_redo`.*
- **O-2** Using an object whose thing no longer exists, also when an undo took it away, raises
  `Error`, whose message says that it no longer exists. When a redo brings it back, the object works
  again. *Checked by: `test_an_edit_is_one_step_of_the_undo_history`, `test_effects_keep_their_identity`,
  `test_reads_what_an_audio_item_plays`.*
- **O-3** Two objects are equal when they stand for the same thing in the same `Project` object.
  Objects can be kept in sets and dictionaries. *Checked by: `test_effects_keep_their_identity`,
  `test_reads_the_master_track`.*
- **O-4** An object that an edit adds exists once the edit is done. Before that, and after the edit
  failed, using it outside the edit raises `ValueError`. *Checked by:
  `test_a_failed_edit_leaves_nothing_behind`, `test_sets_up_an_effect_in_the_edit_that_adds_it`.*
- **O-5** The lists a read gives are of one moment: the tracks of a project, the items, effects and
  sends of a track, the parameters of an effect, the notes and controllers of an item, and the points
  of an automation. A list is read again when the project changes while it is read. *Checked by:
  `test_nothing_comes_between_the_calls_of_a_batch` (the means). Not kept by every read: see D-7.*
- **O-6** The tracks are given from top to bottom without the master track, effects in the order the
  sound passes them, notes ordered by their start. *Checked by: `test_places_and_removes_tracks`,
  `test_effects_keep_their_identity`, `test_changes_only_the_notes_that_differ`.*
- **O-7** `Effect.state()` gives every setting of a VST, CLAP or JS effect as bytes, and raises `Error`
  for one that gives none. That includes a state larger than 48 MiB, 64 MiB in REAPER's text for it,
  which REAPER does not give (P-6). *Checked by: `test_effects_give_and_take_their_state`,
  `test_js_effects_give_and_take_their_state`.*
- **O-8** `Project.transport()` tells whether the project plays, is paused or records, where it plays
  (the edit cursor when it is stopped), and where the edit cursor is, in quarter notes. *Checked by:
  `test_reads_whether_the_project_plays_and_where`. Pausing and recording are untested.*
- **O-9** `Project.play()` starts playing the project from the edit cursor, and leaves a project that
  plays already as it is. `Project.play(start)` first moves the edit cursor to start, a position in
  quarter notes, and a project that plays already plays on from there. It raises `Error` when REAPER does
  not play then, such as when its audio device does not run. `Project.stop()` stops the project.
  *Checked by: `test_reads_whether_the_project_plays_and_where`,
  `test_plays_from_a_position_and_tells_where_the_project_ends`. The error, and a project whose tab is
  not in front, are untested.*
- **O-10** `Effect.show()` opens the window of the effect, floating, and `Effect.hide()` closes it.
  `Effect.shown()` tells whether its window is open, floating or in the window of its chain. The window
  is on the desktop of the REAPER that holds the effect: in sight for the REAPER in use, out of sight
  for a REAPER apart on Windows (A-5). *Checked by: `test_opens_and_closes_the_window_of_an_effect`.*
- **O-11** `Project.length()` tells where the project ends, in quarter notes: at the end of its last
  item, marker or region, or 0 when it has none. *Checked by:
  `test_plays_from_a_position_and_tells_where_the_project_ends`. Markers and regions are untested.*

## 5. Edits

### 5.1 What an edit is

- **E-1** The library changes a project only in an edit, `async with project.edit(name)`. Its methods
  note what to do, and it is done at the end of the block. *Checked by:
  `test_a_failed_edit_leaves_nothing_behind`.*
- **E-2** A finished edit is one step of the undo history, under its name, which undo and redo take
  back and bring back as a whole. This holds also when the edit needs several exchanges with REAPER,
  such as for setting up the effects it adds. An edit that notes nothing makes no step. *Checked by:
  `test_an_edit_is_one_step_of_the_undo_history`, `test_sets_up_an_effect_in_the_edit_that_adds_it`,
  `test_parameters_taken_late_are_in_the_undo_history`, `test_changes_folders_many_times_in_one_edit`.
  An edit that notes nothing is untested.*
- **E-3** When the block raises, nothing is done, and the exception goes on as it was. *Checked by:
  `test_a_failed_edit_leaves_nothing_behind`.*
- **E-4** When a change fails while the edit is done, all of the edit is taken back: no step is added,
  the steps before it stay, effects have their settings back, and the objects it added do not exist.
  REAPER keeps what the edit did up to the failure as a step to redo, which nothing can drop; it is
  named after the edit with " (failed and taken back)", and `redo()` refuses it with `Error`.
  The edit then raises the failure: `Error` when REAPER could not do it, `ValueError` or `TypeError`
  when a value turns out not to fit what the project holds, such as a loop of sends. As REAPER puts some changes into its undo history late, taking the
  edit back may also take back such a change made just before it. *Checked by:
  `test_a_failed_edit_leaves_nothing_behind`, `test_a_failed_edit_keeps_the_steps_before_it`,
  `test_a_failed_edit_gives_effects_their_state_back`,
  `test_an_edit_that_fails_after_setting_a_parameter_closes_its_step`,
  `test_using_what_was_deleted_fails_the_edit`, `test_a_failed_edit_cannot_be_redone`.*
- **E-5** An edit whose task is cancelled while it is done is done completely, and the cancellation
  goes on after that. *Checked by: `test_a_canceled_edit_is_completed`.*
- **E-6** When the program ends before the end of the block, nothing is done. **Untested.** When it
  ends, or its connection breaks, while an edit that needs several exchanges (E-2) is done, the
  plug-in ends the step of the undo history and undoes it, as soon as it sees the connection end: the
  objects the edit added do not exist, the step is named as in E-4, and what is done next makes steps
  of its own. *Checked by: `test_an_edit_whose_program_ends_while_it_is_done_is_taken_back`. Whether
  effects have their settings back then is untested.*
- **E-7** When the project changes elsewhere while an edit is done, the edit is prepared again from
  what is there, up to 5 times, and then raises `Error`. What was changed elsewhere is not lost: the
  functions given to `change_notes`, `change_controllers`, `change_sends`, `change_state` and
  `change_automation` are called again with what is there, and so must depend on their argument only.
  Several such calls on one object in one edit each get what the one before returned, except as E-24
  tells for states. *Checked by:
  `test_notes_changed_elsewhere_meanwhile_are_not_lost`, `test_a_state_changed_meanwhile_is_read_again`,
  `test_changes_sends_while_tracks_move`. Giving up after 5 attempts is untested.*
- **E-8** Edits made at the same time are separate steps, each complete. *Checked by:
  `test_edits_at_the_same_time_do_not_mix`.*
- **E-9** An edit works on its project whichever tab is in front, except that moving tracks and
  freezing need the project in front, and raise `Error` otherwise. *Checked by:
  `test_works_on_the_project_of_a_path_whatever_is_in_front`, `test_moves_tracks_only_in_front`.*
- **E-10** Items an edit adds to a project behind another tab are drawn once that project comes to the
  front. *Checked by: `test_shows_items_added_behind_another_tab`.*

### 5.2 What an edit refuses at once

- **E-11** A method called outside its block, an object of another `Project` object, an object the
  edit removes, and an object that neither exists nor is added by the edit raise `ValueError`; an
  object of the wrong kind raises `TypeError`. *Checked by: `test_rejects_bad_changes_at_once`,
  `test_places_and_removes_tracks`, `test_reads_the_master_track`. Another `Project` is untested.*
- **E-12** A value REAPER cannot hold cannot be made: `Note`, `Controller`, `Tempo`, `Point`, `Send` and
  `Audio` check their fields when they are made, and their docstrings give the ranges. Values read
  from REAPER are given as they are, even outside those ranges. *Checked by:
  `test_values_reaper_cannot_hold_cannot_be_made`, `test_rejects_bad_changes_at_once`,
  `test_places_audio_files`.*

### 5.3 Tracks

- **E-13** A track is added or moved before or after another one, in the same folder as that one, or
  at the end of a folder, with all that is in it. A place in or next to the moved track is refused.
  The selection of tracks stays as it was. *Checked by: `test_moves_tracks_and_folders`,
  `test_changes_folders_many_times_in_one_edit`, `test_rejects_places_that_make_no_sense`.*
- **E-14** The tracks in a folder that is removed stay, in the folder that one was in. *Checked by:
  `test_removing_tracks_keeps_the_folders`.*
- **E-15** `set_track` changes only what is given. The master track takes all but a name, polarity
  and main send. *Checked by: `test_changes_a_track`, `test_reads_the_master_track`.*
- **E-16** `change_sends` keeps what a `Send` does not hold, such as its automation, for a send that
  still goes to the same track. A new send that would lead sound back to where it came from is refused,
  and so is one that takes channels the track does not have. A track sent to gets the channels it
  needs. A loop made otherwise, by moving a track into a folder or by turning on its main send, is not
  refused: REAPER takes such a change, and leaves the way back silent.
  *Checked by: `test_changes_sends_while_tracks_move`, `test_refuses_sends_that_cannot_work`,
  `test_sends_carry_the_sound`. Loops made otherwise are untested.*
- **E-17** `freeze` replaces what a track plays and its effects by a recording, keeping its volume, pan
  and sends, and `unfreeze` brings back the same items, effects and sends, so that their objects work
  again. An edit that freezes or unfreezes does nothing else. A track added in the same edit, a track
  in which nothing would be heard, and a track that is not frozen are refused. When REAPER freezes
  only some of the tracks, such as when the user cancels it, the edit is taken back, unless another
  step came after it, which the `Error` then tells. *Checked by: `test_freezes_and_unfreezes_tracks`,
  `test_refuses_to_freeze_what_cannot_be`, `test_takes_back_only_its_own_step` (the means). A freeze
  REAPER does in part is untested.*

### 5.4 Items, notes and controllers

- **E-18** A MIDI item holds its notes and controllers within its length; a note that ends after it is
  refused. *Checked by: `test_rejects_bad_changes_at_once`, `test_changes_controllers`.*
- **E-19** An audio item plays its file as its `Audio` says, and without a length ends where the file
  does. A file REAPER cannot read, and a start past the end of the file, are refused. Its pitch is
  shifted by up to 48 semitones either way, on top of what its rate does. `set_audio` keeps the
  place, length, fades and name of the item. *Checked by: `test_places_audio_files`,
  `test_reads_what_an_audio_item_plays`, `test_shifts_the_pitch_of_audio`.*
- **E-20** `set_item` moves an item with its notes. It fades an item that exists in and out over
  quarter notes, in one of the shapes `Fade` names, and refuses fades longer than the item. A fade out
  is the fade in of the same shape backwards in time. *Checked by: `test_moves_items_at_any_tempo`,
  `test_fades_items_in_and_out`. A fade with a shape REAPER's window set reads as `None`, which is
  untested.*
- **E-21** `change_notes` and `change_controllers` rewrite only what differs, and keep the other
  events of the item. *Checked by: `test_changes_only_the_notes_that_differ`, `test_changes_controllers`,
  `test_pitch_bend_is_heard`.*

### 5.5 Effects and automation

- **E-22** `add_effect` adds an effect by its name in REAPER to a track or the master track, before
  another effect of that chain or at its end, and refuses a name REAPER has no effect for. The same
  edit can give it parameters, a state and automation. `move_effect` moves an effect before another
  one of its chain or to its end, and it stays the same effect, with its parameters, state and
  automation. Effects are placed after all else the edit does, so its other changes find them where
  they were. *Checked by: `test_effects_keep_their_identity`,
  `test_sets_up_an_effect_in_the_edit_that_adds_it`, `test_places_and_moves_effects`.*
- **E-23** A parameter set in an edit is held by the effect when the edit is done, so that undo and
  redo give it back. *Checked by: `test_parameters_taken_late_are_in_the_undo_history`,
  `test_effects_without_a_state_take_parameters`.*
- **E-24** A state is given only to an effect of the kind it was read from, and is held by the effect
  when the edit is done. The parameters and the state of one effect are set in separate edits. A state
  larger than O-7 reads is refused with `ValueError`. An edit that gives one effect a state more than
  once has it take each in turn, in the same step of the undo history: a function given to
  `change_state` after that gets the state the effect holds once it has taken the one before, which
  the effect may have changed, such as with what it loaded. Such an edit cannot remove the effect or
  its track. *Checked by: `test_effects_give_and_take_their_state`,
  `test_js_effects_give_and_take_their_state`, `test_an_edit_that_fails_after_setting_a_parameter_closes_its_step`,
  `test_a_state_given_again_gets_what_the_effect_made_of_the_one_before`.*
- **E-25** An automation holds the points given and no others, and without points the fader or
  parameter applies alone again. It is heard as written. *Checked by:
  `test_automates_tracks_and_effects`, `test_automation_has_only_the_points_it_was_given`,
  `test_automation_is_heard`.*
- **E-26** `set_tempo` sets the tempo at the start of the project, and items keep their places in
  quarter notes. *Checked by: `test_moves_items_at_any_tempo`.*

### 5.6 Copies

- **E-27** `duplicate` copies a track right below it, with the tracks in it when it is a folder, and in
  the same folder, or an item to a given place on its track, or right after it. A copy has the
  items, effects, notes and freeze of the original, is not linked to it, and is a new object. The
  selection of tracks and items stays. Only the project in front is duplicated in, an edit that
  duplicates does nothing else, and a track cannot be duplicated together with a folder it is in.
  *Checked by: `test_duplicates_tracks_and_items`. Copies of frozen tracks and of automation are
  untested.*

## 6. Rendering

- **R-1** `render()` renders a copy of the project as it is at the call, in a REAPER apart. The project
  in use keeps its undo history, render settings, solos and the tab in front, and REAPER stays free to
  use meanwhile. *Checked by: `test_renders_to_a_wav_file`, `test_renders_tracks_alone_and_a_part_of_the_project`,
  `test_works_on_the_project_of_a_path_whatever_is_in_front`.*
- **R-2** A file is a 24-bit stereo WAV at the project's sample rate, of what the master track puts
  out. *Checked by: the length and samples read in `test_renders_tracks_alone_and_a_part_of_the_project`
  and `test_tells_when_only_silence_was_rendered`. The sample rate is untested.*
- **R-3** All outputs of one call are rendered one after the other with the effects loaded once.
  Instruments that play several versions of a hit in turn go on with the next version from one file to
  the next, and the first file is the same whenever it is rendered. *Checked by:
  `test_renders_to_a_wav_file` (several outputs). The versions of hits are untested.*
- **R-4** In the file of a `Solo`, only its tracks are heard, as with their solo buttons on: through
  their folders, what they send to and the master track. A folder is heard with what is in it. A plain
  path is rendered with the solos the project has. A `Solo` with `master_effects=False` leaves out the
  effects of the master track, but not its volume and pan, and the project keeps them. *Checked by:
  `test_renders_tracks_alone_and_a_part_of_the_project`,
  `test_renders_without_the_effects_of_the_master_track`. What soloed tracks send is untested.*
- **R-5** `start` and `end` choose the part to render. With `end`, the file ends right there; without,
  it goes on one second past the end of the project, which is its last item, marker, region or tempo
  marker. A note held over `start` is played from there.
  A file begins without the sound of the one rendered before it. *Checked by:
  `test_renders_tracks_alone_and_a_part_of_the_project`, `test_renders_to_a_wav_file`,
  `test_a_file_begins_without_the_sound_of_the_one_before`.*
- **R-6** Before anything is rendered, these raise: an empty project, a `start` at or after the end of
  the project, an `end` not after `start`, two outputs to the same file (on Windows, also when their
  names differ only in letter case), a `$` in a file name, a path
  that is not absolute or does not end in `.wav`, a `Solo` without tracks or with something else than a
  track, and a track that no longer exists. *Checked by: `test_renders_to_a_wav_file`,
  `test_renders_tracks_alone_and_a_part_of_the_project`. The `$` is untested.*
- **R-7** A file that exists raises `Error` before anything is rendered, unless `overwrite` is given,
  which replaces the files named and no others. When rendering fails, the files rendered before stay,
  and a file to overwrite may be gone already. *Checked by: `test_renders_over_a_file_only_when_told_to`,
  `test_renders_to_a_wav_file`.*
- **R-8** When every sample of a file is 0, `render()` raises `Error` naming the files once all are
  rendered, and leaves them. `allow_silence` turns this off. A faint sound is not silence. *Checked by:
  `test_tells_when_only_silence_was_rendered`.*
- **R-9** Missing directories are made. *Checked by: `test_renders_to_a_wav_file`.*

## 7. The plug-in

- **P-1** The plug-in serves REAPER's API over Cap'n Proto RPC on `0.0.0.0:47800`, or on the address
  in the environment variable `REABRIDGE_LISTEN` when REAPER starts. It asks for no authentication:
  whoever reaches the port controls REAPER. **Untested.**
- **P-2** Every function of the pinned SDK's `reaper_plugin_functions.h` whose parameters can be told
  apart by type and direction is a method of `Reaper` in `schema/reaper.capnp`, named in lower camel
  case after it (`naming.py`), with the mapping of parameters described at the top of
  `tools/generate.py`. The functions left out are listed by `mise run generate`. *Checked by: the build,
  which fails when the schema is not what the header gives; `test_takes_keyword_arguments_by_schema_name`,
  `test_takes_sizes`, `test_reads_midi_events_as_bytes`.*
- **P-3** The schema is committed, and the ordinal of a method never changes. **Untested.**
- **P-4** A function the running REAPER does not have fails with an error saying so; the others work.
  **Untested.**
- **P-5** Every call runs on REAPER's main thread. Calls made one by one are separate: the user and
  other clients may act between them. A handle a call returns can be passed to further calls before
  its answer arrives. *Checked by: `test_passes_a_handle_before_its_answer_arrives`,
  `test_runs_concurrent_calls_together`.*
- **P-6** A call answers with the C function's return value, followed by its output parameters. A text
  or handle that is null is absent (`None` in Python). A text REAPER writes is given room for 64 MiB
  where the SDK names its parameter `NeedBig`, as for chunks and states of effects, and for 64 KiB
  elsewhere; what does not fit is cut or missing, as REAPER leaves it. Messages of up to 1 GiB are read
  on both sides. *Checked by: `test_returns_the_value_of_a_function`,
  `test_answers_output_parameters_after_the_return_value`, `test_answers_none_for_a_missing_object`,
  `test_answers_large_texts_whole`.*
- **P-7** Tracks, items, takes, envelopes, markers and regions are handles that find their object by
  its GUID. A handle never reaches another object, follows its own through undo and redo, and fails
  once it no longer exists. Projects, MIDI editors and sections of the action list are found by their
  address, and the sources of takes while a take uses them. *Checked by:
  `test_a_handle_never_reaches_another_object`, `test_handles_follow_their_objects_through_undo_and_redo`,
  `test_fails_a_call_on_a_deleted_object`, `test_follows_markers_and_regions`, `test_works_a_midi_editor`,
  `test_lists_actions`, `test_finds_a_take_by_guid`.*
- **P-8** Audio accessors and sources a client creates belong to it, until a take is given a source.
  They are destroyed once, when the client lets go of them, disconnects or destroys them; using them
  after that fails. The source a take had before it was given another is destroyed, unless an open
  project still uses it. *Checked by:
  `test_reads_samples`, `test_reads_peaks`, `test_gives_a_source_to_a_take`, `test_destroys_a_source_once`.*
- **P-9** A batch records calls and runs them in one go on the main thread, with nothing in between,
  once `run()` is called; when the client goes away earlier, nothing of it runs. Calls on `check` and
  `expect` run first, and when one fails, nothing else runs. Then calls on `attempt` and `require` run in
  order until one fails, `require` failing also on a return value of `false`, a negative integer or
  null. Calls on `cleanup` run after those in any case, and calls on `recovery` last, only when a call
  on `attempt`, `require` or `cleanup` failed. `run()` raises the first failure, and can be called once. *Checked by:
  `test_a_batch_uses_handles_its_own_calls_return`, `test_a_failed_batch_skips_the_rest_and_recovers`,
  `test_a_batch_that_is_never_run_does_nothing`, `test_nothing_comes_between_the_calls_of_a_batch`,
  `test_a_batch_fails_when_what_was_read_has_changed`. Recovery after a failed cleanup is untested.*
- **P-10** A call on `expect(text)` fails the batch unless the first text it answers is `text`, or none
  when `text` is null. *Checked by: `test_a_batch_fails_when_what_was_read_has_changed`.*
- **P-11** A deferred batch is run by the plug-in, once, as soon as its calls on `expect` answer what
  they are to, also after its client has gone; it is discarded when a call on `check` fails.
  `defer()` returns after a first try, which may have run it. Its calls answer the client with an
  error. *Checked by:
  `test_a_deferred_batch_waits_until_what_it_expects_holds`,
  `test_a_deferred_batch_is_discarded_once_a_check_fails`.*
- **P-12** `reabridge.raw` names REAPER's functions by their C names, takes the parameters in their C
  order or by their names in the schema, and refuses a function the plug-in does not serve. Connections
  of one thread can be open at once and closed in any order. *Checked by:
  `test_creates_and_names_a_track`, `test_takes_keyword_arguments_by_schema_name`,
  `test_rejects_a_function_it_does_not_serve`, `test_connections_of_a_thread_overlap_in_any_order`.*
- **P-13** A guarded batch is run by the plug-in, once, when its client releases the guard or its
  connection ends, unless a call on `check` fails or one on `expect` does not answer what it is to.
  Its calls answer the client with an error. It is not run when REAPER quits. *Checked by:
  `test_a_guarded_batch_runs_when_let_go_of`. That it does not run when REAPER quits is untested.*

## 8. Versions

- **V-1** The plug-in and the library are used at the same commit. Nothing checks this: a client of
  another commit may call a method the plug-in does not have, which fails, or rely on behaviour it does
  not have. **Untested.**

## 9. Not promised

- **N-1** Time. No call has a time limit, except for starting a REAPER apart (A-4) and its windows on
  Windows (A-5). While REAPER shows a window that waits for an answer, every call waits with it.
- **N-2** The wording of error messages. The type of the exception is promised (S-5), the text is
  meant for people.
- **N-3** Objects after their file was closed and opened again. They may or may not work: read the
  tracks again.
- **N-4** What happens between calls made with `reabridge.raw`, which offers none of the promises of
  sections 4 and 5. A program that changes a project with it can break what the library relies on.
- **N-5** Security. See P-1.
- **N-6** Meaning. The library prevents what REAPER's window prevents, not mistakes of meaning such as
  removing the wrong track, which `undo()` takes back.
- **N-7** The render settings the library does not set, such as dither and normalization, which come
  from the project.
- **N-8** Reads of one object that are not lists, such as `Item.read()` or `AudioItem.audio()`, may
  combine values from before and after a change that came in between.

## 10. Known deviations

Where the code does not keep a promise, or its docstrings say more than it keeps. They were found by
reading the code, and are not reproduced by tests unless said.

None are known.
