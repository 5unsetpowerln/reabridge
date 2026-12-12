@0xf7372c50e9f58777;

interface Reaper {
  ping @0 (message :Text) -> (message :Text);
  getAppVersion @1 () -> (version :Text);
}
