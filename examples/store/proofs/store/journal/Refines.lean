import Qe2ba4b5c29b52ea7.Generated
import Qe2ba4b5c29b52ea7.Spec

namespace Qe2ba4b5c29b52ea7
theorem replay_ok (old : Bool) :
    Qe2ba4b5c29b52ea7Rust.journal.should_revoke old = Aeneas.Std.Result.ok (expected old) := by
  cases old <;> rfl
end Qe2ba4b5c29b52ea7
