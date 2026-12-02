pub mod journal;

pub fn revoke_on_replay(old: bool) -> bool {
    journal::should_revoke(old)
}

#[cfg(test)]
mod tests {
    #[test]
    fn old_request_keeps_connection() {
        assert!(!super::revoke_on_replay(true));
        assert!(super::revoke_on_replay(false));
    }
}
