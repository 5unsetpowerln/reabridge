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

  calls @0 () -> (attempt :Reaper, require :Reaper, cleanup :Reaper, recovery :Reaper);
  # attempt and require record the calls of the batch, in the order they arrive. When one throws,
  # the batch fails and the calls after it are skipped. A call on require also fails the batch
  # when REAPER reports failure through its return value: false, null or a negative number.
  #
  # The calls on cleanup run after those, whether or not the batch failed. The calls on recovery
  # run last, and only if it failed.

  run @1 () -> ();
  # Runs the batch, once. Throws what made it fail.

  expect @2 (text :Text) -> (reaper :Reaper);
  # Like attempt, but a call on it fails the batch unless the first text it answers is this text, or
  # it answers none when this is null. Checks that what the client read earlier still holds, such
  # as which effect is at an index. Use the Reaper only once it has arrived: calls made on it
  # before that may be recorded after later calls.
}
