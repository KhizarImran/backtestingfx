// `cargo test` compiles and runs the example in the Rust guide.
#[cfg(doctest)]
#[doc = include_str!("../docs/rust.md")]
struct RustGuide;

// PyO3 must see literal field attributes when its class macro expands.
// Emit the same struct without Python attributes for a native-only build.
macro_rules! python_fields {
    (
        #[pyclass $($options:tt)*]
        $(#[$attribute:meta])*
        pub struct $name:ident {
            $($(#[$field_attr:meta])* $vis:vis $field:ident: $ty:ty $(=> $getter:meta)?,)*
        }
    ) => {
        #[cfg(feature = "python")]
        #[pyclass $($options)*]
        $(#[$attribute])*
        pub struct $name {
            $($(#[$field_attr])* $(#[$getter])? $vis $field: $ty,)*
        }

        #[cfg(not(feature = "python"))]
        $(#[$attribute])*
        pub struct $name {
            $($(#[$field_attr])* $vis $field: $ty,)*
        }
    };
}

pub mod broker;
pub mod data;
pub mod engine;
pub mod execution;
pub mod margin;
pub mod optimise;
pub mod stats;
pub mod strategy;
pub mod swap;
pub mod types;
#[cfg(feature = "python")]
mod validation;

#[cfg(feature = "python")]
use pyo3::prelude::*;

#[cfg(feature = "python")]
#[pymodule]
fn _backtestingfx(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<types::Bar>()?;
    m.add_class::<stats::Stats>()?;
    m.add_class::<broker::Broker>()?;
    m.add_class::<engine::Engine>()?;
    m.add_class::<types::Position>()?;
    m.add_class::<types::Trade>()?;
    m.add_class::<swap::SwapConfig>()?;
    m.add_class::<types::SwapCharge>()?;
    m.add_class::<margin::MarginConfig>()?;
    m.add_class::<margin::OrderResult>()?;
    m.add_class::<margin::OrderRejection>()?;
    m.add_class::<margin::Liquidation>()?;
    m.add_function(wrap_pyfunction!(optimise::run_grid, m)?)?;
    m.add_function(wrap_pyfunction!(validation::config, m)?)?;
    m.add_function(wrap_pyfunction!(data::bars_from_columns, m)?)?;
    Ok(())
}
