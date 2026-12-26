//! 请求取消标志。
//!
//! 接收循环处理 `cancel` 请求时点亮目标请求的标志；解析器与抽帧公共路径在检查点
//! 调用 [`CancelToken::check`]，被点亮后以 `cancelled` 结束。

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use crate::error::{KernelError, KernelResult};

/// 可克隆的取消标志；克隆共享同一份状态。
#[derive(Debug, Clone, Default)]
pub struct CancelToken {
    flag: Arc<AtomicBool>,
}

impl CancelToken {
    pub fn new() -> Self {
        Self::default()
    }

    /// 点亮标志；幂等。
    pub fn cancel(&self) {
        self.flag.store(true, Ordering::SeqCst);
    }

    pub fn is_cancelled(&self) -> bool {
        self.flag.load(Ordering::SeqCst)
    }

    /// 检查点：已取消时返回 `cancelled`。
    pub fn check(&self) -> KernelResult<()> {
        if self.is_cancelled() {
            return Err(KernelError::cancelled());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;

    #[test]
    fn clones_share_the_flag() {
        let token = CancelToken::new();
        let clone = token.clone();
        assert!(token.check().is_ok());
        clone.cancel();
        assert!(token.is_cancelled());
        let err = token.check().unwrap_err();
        assert_eq!(err.code, ErrorCode::Cancelled);
    }
}
