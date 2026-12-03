import Qe2ba4b5c29b52ea7.Generated
namespace Qe2ba4b5c29b52ea7
def KeepsOld : Prop := Qe2ba4b5c29b52ea7Rust.journal.should_revoke true = Aeneas.Std.Result.ok false
def RevokesCurrent : Prop := Qe2ba4b5c29b52ea7Rust.journal.should_revoke false = Aeneas.Std.Result.ok true
end Qe2ba4b5c29b52ea7
