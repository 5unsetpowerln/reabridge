@0xb2d7c1f0a6e34915;
# The plug-in's entry point: what a client gets when it connects.

using Cxx = import "/capnp/c++.capnp";
$Cxx.namespace("reabridge::rpc");

using Reaper = import "reaper.capnp".Reaper;

interface Bridge {
  reaper @0 () -> (reaper :Reaper);
  # REAPER's API. Each call runs on its own; REAPER does other work in between.

  batch @1 () -> (batch :Batch);
  # Starts a batch of calls that run together.
}

interface Batch {
  # Records calls and runs them in one go on REAPER's main thread, so that neither the user nor
  # another client can act in between. Nothing runs before run() is called: when the client goes
  # away earlier, the batch is discarded.
  #
  # The calls made on each Reaper below are answered only once the batch has run. The handle a
  # call is to return can already be passed to later calls (promise pipelining).

  calls @0 () -> (check :Reaper, attempt :Reaper, require :Reaper, cleanup :Reaper, recovery :Reaper);
  # The calls on check run first, and are to change nothing. When one throws, the batch fails and
  # nothing else of it runs.
  #
  # attempt and require record the calls that do the work, in the order they arrive. When one
  # throws, the batch fails and the calls after it are skipped. A call on require also fails the
  # batch when REAPER reports failure through its return value: false, null or a negative integer.
  #
  # The calls on cleanup run after those, whether or not one failed. The calls on recovery run
  # last, and only if a call on attempt, require or cleanup failed.

  run @1 () -> ();
  # Runs the batch, once. Throws what made it fail.

  expect @2 (text :Text) -> (reaper :Reaper);
  # Like check, but a call on it fails the batch unless the first text it answers is this text, or
  # it answers none when this is null. Checks that what the client read earlier still holds, such
  # as which effect is at an index.

  defer @3 () -> ();
  # Has the plug-in run the batch, once, as soon as the calls on expect answer what they are to.
  # It tries at once, and returns after that try, which may have run the batch. Until they answer
  # so, they are tried again every 100 ms, also after the client has gone. When a call on check throws, the batch is discarded: such a call can watch that
  # what the batch is about still exists.
  #
  # What the calls answer then is told to nobody. The client gets an error for each right away.

  guard @4 () -> (guard :Guard);
  # Has the plug-in run the batch, once, when the client lets go of the guard, or its connection
  # ends. Then it is like a deferred batch tried once: when a call on check throws, or one on
  # expect does not answer what it is to, nothing of it runs. Such a call can watch whether the
  # batch is still needed, such as whether what it is to undo is still open.
  #
  # What the calls answer is told to nobody. The client gets an error for each right away.
}

interface Guard {
  # Holds a batch back. Letting go of it runs the batch.
}
