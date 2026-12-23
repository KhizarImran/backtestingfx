//! Checked market-data parsing shared by Python buffers and native CSV input.

use crate::types::Bar;
use chrono::{DateTime, NaiveDate, NaiveDateTime};
#[cfg(feature = "python")]
use pyo3::{
    buffer::{Element, PyBuffer, ReadOnlyCell},
    exceptions::PyValueError,
    prelude::*,
};
use std::collections::HashMap;
use std::fmt;
use std::fs::File;
use std::io::Read;

#[derive(Debug)]
pub enum DataError {
    ReferenceRow {
        index: usize,
    },
    MissingPrice {
        index: usize,
    },
    Price {
        index: usize,
        field: &'static str,
    },
    Volume {
        index: usize,
    },
    Range {
        index: usize,
    },
    TimestampOrder {
        index: usize,
    },
    MissingColumn(&'static str),
    DuplicateColumn(String),
    Number {
        index: usize,
        field: &'static str,
        value: String,
    },
    Timestamp {
        index: usize,
        value: String,
    },
    Io(std::io::Error),
    Csv(csv::Error),
}

impl fmt::Display for DataError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::ReferenceRow { index } => write!(
                f,
                "bar {index}: reference row keys must be dense positions starting at zero"
            ),
            Self::MissingPrice { index } => {
                write!(f, "bar {index}: OHLC values must not be missing (NaN)")
            }
            Self::Price { index, field } => {
                write!(f, "bar {index}: {field} must be positive and finite")
            }
            Self::Volume { index } => {
                write!(f, "bar {index}: volume must be nonnegative and finite")
            }
            Self::Range { index } => write!(
                f,
                "bar {index}: OHLC must satisfy low <= open/close <= high"
            ),
            Self::TimestampOrder { index } => write!(
                f,
                "bar {index}: timestamps must be strictly increasing in whole seconds; duplicate or out-of-order timestamp"
            ),
            Self::MissingColumn(field) => write!(f, "CSV missing required column: {field}"),
            Self::DuplicateColumn(field) => {
                write!(f, "CSV has duplicate columns after normalization: {field}")
            }
            Self::Number {
                index,
                field,
                value,
            } => write!(
                f,
                "bar {index}: {field} must be a real number, got {value:?}"
            ),
            Self::Timestamp { index, value } => write!(
                f,
                "bar {index}: timestamp must be an RFC 3339/ISO datetime or integer epoch with explicit TimestampUnit, got {value:?}"
            ),
            Self::Io(error) => write!(f, "could not read market data: {error}"),
            Self::Csv(error) => write!(f, "could not parse market-data CSV: {error}"),
        }
    }
}

impl std::error::Error for DataError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            Self::Csv(error) => Some(error),
            Self::Price { .. }
            | Self::ReferenceRow { .. }
            | Self::MissingPrice { .. }
            | Self::Volume { .. }
            | Self::Range { .. }
            | Self::TimestampOrder { .. }
            | Self::MissingColumn(_)
            | Self::DuplicateColumn(_)
            | Self::Number { .. }
            | Self::Timestamp { .. } => None,
        }
    }
}

impl From<std::io::Error> for DataError {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error)
    }
}

impl From<csv::Error> for DataError {
    fn from(error: csv::Error) -> Self {
        Self::Csv(error)
    }
}

#[cfg(feature = "python")]
impl From<DataError> for PyErr {
    fn from(error: DataError) -> Self {
        PyValueError::new_err(error.to_string())
    }
}

pub(crate) fn validate_bar(bar: &Bar, index: usize) -> Result<(), DataError> {
    for (field, value) in [
        ("open", bar.open),
        ("high", bar.high),
        ("low", bar.low),
        ("close", bar.close),
    ] {
        if !value.is_finite() || value <= 0.0 {
            return Err(DataError::Price { index, field });
        }
    }
    if !bar.volume.is_finite() || bar.volume < 0.0 {
        return Err(DataError::Volume { index });
    }
    if bar.low > bar.high
        || bar.open < bar.low
        || bar.open > bar.high
        || bar.close < bar.low
        || bar.close > bar.high
    {
        return Err(DataError::Range { index });
    }
    Ok(())
}

#[derive(Default)]
struct Validator {
    previous: Option<i64>,
    index: usize,
}

impl Validator {
    fn check(&mut self, bar: &Bar) -> Result<(), DataError> {
        validate_bar(bar, self.index)?;
        if self
            .previous
            .is_some_and(|timestamp| bar.timestamp <= timestamp)
        {
            return Err(DataError::TimestampOrder { index: self.index });
        }
        self.previous = Some(bar.timestamp);
        self.index += 1;
        Ok(())
    }
}

pub fn validate_bars(data: &[Bar]) -> Result<(), DataError> {
    let mut validator = Validator::default();
    for bar in data {
        validator.check(bar)?;
    }
    Ok(())
}

#[cfg(feature = "python")]
pub(crate) type BarColumns = (PyBuffer<i64>, [PyBuffer<f64>; 5]);

#[derive(Debug, Clone, Copy)]
pub(crate) enum InputValidation {
    StrictFx,
    #[cfg(any(feature = "python", test))]
    ReferenceRows,
}

#[cfg(feature = "python")]
impl InputValidation {
    pub(crate) fn parse(value: &str) -> PyResult<Self> {
        match value {
            "fx" => Ok(Self::StrictFx),
            "reference" => Ok(Self::ReferenceRows),
            _ => Err(PyValueError::new_err(
                "validation must be 'fx' or 'reference'",
            )),
        }
    }
}

#[cfg(feature = "python")]
fn column_slice<'a, T: Element>(
    py: Python<'a>,
    buffer: &'a PyBuffer<T>,
    count: usize,
) -> PyResult<&'a [ReadOnlyCell<T>]> {
    // PyO3 0.28.3 accepts a foreign-endian prefix on some platforms.
    let foreign_endian = match buffer.format().to_bytes().first() {
        Some(b'>' | b'!') => cfg!(target_endian = "little"),
        Some(b'<') => cfg!(target_endian = "big"),
        _ => false,
    };
    if foreign_endian {
        return Err(PyValueError::new_err(
            "bar columns must use native byte order",
        ));
    }
    if buffer.dimensions() != 1 || buffer.item_count() != count {
        return Err(PyValueError::new_err(
            "bar columns must be one-dimensional and have equal lengths",
        ));
    }
    buffer
        .as_slice(py)
        .ok_or_else(|| PyValueError::new_err("bar columns must be C-contiguous"))
}

#[cfg(feature = "python")]
#[pyfunction(name = "_bars_from_columns")]
#[pyo3(signature = (columns, *, validation="fx"))]
pub(crate) fn bars_from_columns(
    py: Python<'_>,
    columns: BarColumns,
    validation: &str,
) -> PyResult<Vec<Bar>> {
    bars_from_columns_with_policy(py, columns, InputValidation::parse(validation)?)
}

#[cfg(feature = "python")]
pub(crate) fn bars_from_columns_with_policy(
    py: Python<'_>,
    columns: BarColumns,
    policy: InputValidation,
) -> PyResult<Vec<Bar>> {
    let (timestamps, values) = columns;
    let count = timestamps.item_count();
    let timestamps = column_slice(py, &timestamps, count)?;
    let [open, high, low, close, volume] = &values;
    let open = column_slice(py, open, count)?;
    let high = column_slice(py, high, count)?;
    let low = column_slice(py, low, count)?;
    let close = column_slice(py, close, count)?;
    let volume = column_slice(py, volume, count)?;
    let mut validator = Validator::default();
    let mut data = Vec::with_capacity(count);
    for i in 0..count {
        let bar = Bar::new(
            timestamps[i].get(),
            open[i].get(),
            high[i].get(),
            low[i].get(),
            close[i].get(),
            volume[i].get(),
        );
        match policy {
            InputValidation::StrictFx => validator.check(&bar)?,
            InputValidation::ReferenceRows => {
                if i64::try_from(i).ok() != Some(bar.timestamp) {
                    return Err(DataError::ReferenceRow { index: i }.into());
                }
                if [bar.open, bar.high, bar.low, bar.close]
                    .iter()
                    .any(|value| value.is_nan())
                {
                    return Err(DataError::MissingPrice { index: i }.into());
                }
            }
        }
        data.push(bar);
    }
    Ok(data)
}

/// Load checked, chronologically ordered OHLCV data; volume is optional.
/// Naive ISO datetimes are UTC; offsets normalize to UTC. Fractions floor.
/// For integer epoch input, use [`load_csv_with_timestamp_unit`].
pub fn load_csv(path: &str) -> Result<Vec<Bar>, DataError> {
    read_csv(File::open(path)?)
}

/// Units for signed integer epoch timestamps in CSV input.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TimestampUnit {
    Seconds,
    Milliseconds,
    Microseconds,
    Nanoseconds,
}

impl TimestampUnit {
    fn per_second(self) -> i128 {
        match self {
            Self::Seconds => 1,
            Self::Milliseconds => 1_000,
            Self::Microseconds => 1_000_000,
            Self::Nanoseconds => 1_000_000_000,
        }
    }
}

/// Load CSV with explicit units for integer epoch fields. Datetime fields keep
/// the same UTC policy as [`load_csv`], independently of this setting.
pub fn load_csv_with_timestamp_unit(
    path: &str,
    unit: TimestampUnit,
) -> Result<Vec<Bar>, DataError> {
    read_csv_with_timestamp_unit(File::open(path)?, Some(unit))
}

fn parse_timestamp(value: &str, unit: Option<TimestampUnit>) -> Option<i64> {
    let value = value.trim();
    let digits = value.trim_start_matches(['+', '-']);
    if !digits.is_empty() && digits.bytes().all(|digit| digit.is_ascii_digit()) {
        let raw = value.parse::<i128>().ok()?;
        return i64::try_from(raw.div_euclid(unit?.per_second())).ok();
    }
    if let Ok(time) = DateTime::parse_from_rfc3339(value) {
        // Leap seconds have no representation in the engine's POSIX clock.
        return (time.timestamp_subsec_nanos() < 1_000_000_000).then(|| time.timestamp());
    }
    for format in ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f"] {
        if let Ok(time) = NaiveDateTime::parse_from_str(value, format) {
            let time = time.and_utc();
            return (time.timestamp_subsec_nanos() < 1_000_000_000).then(|| time.timestamp());
        }
    }
    NaiveDate::parse_from_str(value, "%Y-%m-%d")
        .ok()?
        .and_hms_opt(0, 0, 0)
        .map(|time| time.and_utc().timestamp())
}

fn read_csv(reader: impl Read) -> Result<Vec<Bar>, DataError> {
    read_csv_with_timestamp_unit(reader, None)
}

fn read_csv_with_timestamp_unit(
    reader: impl Read,
    unit: Option<TimestampUnit>,
) -> Result<Vec<Bar>, DataError> {
    let mut reader = csv::Reader::from_reader(reader);
    let mut columns = HashMap::new();
    for (index, name) in reader.headers()?.iter().enumerate() {
        let name = name.to_lowercase();
        if columns.insert(name.clone(), index).is_some() {
            return Err(DataError::DuplicateColumn(name));
        }
    }
    let column = |name: &'static str| {
        columns
            .get(name)
            .copied()
            .ok_or(DataError::MissingColumn(name))
    };
    let timestamp = column("timestamp")?;
    let prices = [
        column("open")?,
        column("high")?,
        column("low")?,
        column("close")?,
    ];
    let volume = columns.get("volume").copied();
    let mut data = Vec::new();
    let mut validator = Validator::default();
    for (index, record) in reader.records().enumerate() {
        let record = record?;
        let time =
            parse_timestamp(&record[timestamp], unit).ok_or_else(|| DataError::Timestamp {
                index,
                value: record[timestamp].to_owned(),
            })?;
        let number = |column: usize, field| {
            record[column]
                .parse::<f64>()
                .map_err(|_| DataError::Number {
                    index,
                    field,
                    value: record[column].to_owned(),
                })
        };
        let bar = Bar::new(
            time,
            number(prices[0], "open")?,
            number(prices[1], "high")?,
            number(prices[2], "low")?,
            number(prices[3], "close")?,
            volume
                .map(|column| number(column, "volume"))
                .transpose()?
                .unwrap_or(0.0),
        );
        validator.check(&bar)?;
        data.push(bar);
    }
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::Engine;

    #[test]
    fn csv_timestamps_match_python_shared_fixture() {
        let csv = include_str!("../tests/data/timestamps.csv");
        let bars = read_csv(csv.as_bytes()).unwrap();
        assert_eq!(
            bars.iter().map(|bar| bar.timestamp).collect::<Vec<_>>(),
            [-2, -1, 0, 1767225600, 1767225601, 1767312000]
        );
    }

    #[test]
    fn csv_numeric_units_floor_exactly_and_require_a_unit() {
        for unit in [
            TimestampUnit::Seconds,
            TimestampUnit::Milliseconds,
            TimestampUnit::Microseconds,
            TimestampUnit::Nanoseconds,
        ] {
            let factor = unit.per_second();
            let csv = format!(
                "timestamp,open,high,low,close\n{},1,1,1,1\n0,1,1,1,1\n{},1,1,1,1\n",
                -factor,
                1767225600 * factor
            );
            assert!(matches!(
                read_csv(csv.as_bytes()),
                Err(DataError::Timestamp { index: 0, .. })
            ));
            let bars = read_csv_with_timestamp_unit(csv.as_bytes(), Some(unit)).unwrap();
            assert_eq!(
                bars.iter().map(|bar| bar.timestamp).collect::<Vec<_>>(),
                [-1, 0, 1767225600]
            );
            assert_eq!(parse_timestamp("-1", Some(unit)), Some(-1));
        }
        for seconds in [i64::MIN, i64::MAX, 2_i64.pow(53) + 1] {
            for unit in [TimestampUnit::Seconds, TimestampUnit::Nanoseconds] {
                let raw = i128::from(seconds) * unit.per_second();
                assert_eq!(parse_timestamp(&raw.to_string(), Some(unit)), Some(seconds));
            }
        }
        for value in [
            "9223372036854775808",
            "-9223372036854775809",
            "NaN",
            "inf",
            "",
            "1.5",
            "2016-12-31T23:59:60Z",
        ] {
            assert_eq!(parse_timestamp(value, Some(TimestampUnit::Seconds)), None);
        }
    }

    #[test]
    fn prices_volume_and_ranges_are_checked_without_rejecting_flat_bars() {
        for value in [0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            for field in 0..4 {
                let mut prices = [1.1; 4];
                prices[field] = value;
                assert!(matches!(
                    Bar::try_new(0, prices[0], prices[1], prices[2], prices[3], 0.0),
                    Err(DataError::Price { .. })
                ));
            }
        }
        for volume in [-1.0, f64::NAN, f64::INFINITY] {
            assert!(matches!(
                Bar::try_new(0, 1.1, 1.1, 1.1, 1.1, volume),
                Err(DataError::Volume { .. })
            ));
        }
        assert!(matches!(
            Bar::try_new(0, 1.5, 1.4, 1.0, 1.2, 0.0),
            Err(DataError::Range { .. })
        ));
        assert!(matches!(
            Bar::try_new(0, 1.1, 1.4, 1.0, 0.9, 0.0),
            Err(DataError::Range { .. })
        ));
        assert!(Bar::try_new(0, 1.1, 1.1, 1.1, 1.1, 0.0).is_ok());
    }

    #[test]
    fn checked_native_engine_rejects_duplicates_and_backwards_bars() {
        for times in [[1, 1], [1, 0]] {
            let data = times
                .map(|time| Bar::new(time, 1.1, 1.1, 1.1, 1.1, 0.0))
                .to_vec();
            assert!(matches!(
                Engine::try_new(data, 10_000.0, 0.0, 0.0, 100_000.0, 1.0),
                Err(DataError::TimestampOrder { index: 1 })
            ));
        }
        assert!(validate_bars(&[]).is_ok());
        assert!(Engine::try_new(Vec::new(), 10_000.0, 0.0, 0.0, 100_000.0, 1.0).is_ok());
        let data = vec![
            Bar::new(0, 1.1, 1.1, 1.1, 1.1, 0.0),
            Bar::new(1, 1.1, 1.1, 1.1, f64::NAN, 0.0),
        ];
        assert!(matches!(
            Engine::try_new(data, 10_000.0, 0.0, 0.0, 100_000.0, 1.0),
            Err(DataError::Price {
                index: 1,
                field: "close"
            })
        ));
    }

    #[test]
    fn csv_resolves_case_insensitive_columns_by_name_and_defaults_volume() {
        let csv = "Close,HIGH,Timestamp,Open,LOW\n1.2,1.3,2026-01-01T00:00:00Z,1.1,1.0\n";
        let data = read_csv(csv.as_bytes()).unwrap();
        assert_eq!(data.len(), 1);
        let bar = &data[0];
        assert_eq!(bar.timestamp, 1767225600);
        assert_eq!(
            (bar.open, bar.high, bar.low, bar.close, bar.volume),
            (1.1, 1.3, 1.0, 1.2, 0.0)
        );
        assert!(
            read_csv("timestamp,open,high,low,close,volume\n".as_bytes())
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn csv_returns_errors_for_bad_schema_values_and_record_lengths() {
        for (csv, expected) in [
            ("open,high,low,close\n", "timestamp"),
            ("timestamp,open,Open,high,low,close\n", "duplicate"),
            (
                "timestamp,open,high,low,close\ninvalid,1,1,1,1\n",
                "RFC 3339",
            ),
            (
                "timestamp,open,high,low,close\n2026-01-01T00:00:00Z,no,1,1,1\n",
                "open",
            ),
            (
                "timestamp,open,high,low,close\n2026-01-01T00:00:00Z,1,1,1,NaN\n",
                "close",
            ),
            (
                "timestamp,open,high,low,close\n2026-01-01T00:00:00Z,2,1,1,1\n",
                "OHLC",
            ),
            (
                "timestamp,open,high,low,close\n2026-01-01T00:00:00Z,1,1\n",
                "CSV",
            ),
        ] {
            let error = read_csv(csv.as_bytes()).err().unwrap();
            assert!(error.to_string().contains(expected), "{error}");
        }
    }

    #[test]
    fn csv_checks_converted_timestamp_order_and_propagates_io_failure() {
        for last in [
            "2026-01-01T00:00:00Z",
            "2025-12-31T23:59:00Z",
            "2026-01-01T00:00:00.5Z",
        ] {
            let csv = format!(
                "timestamp,open,high,low,close\n2026-01-01T00:00:00Z,1,1,1,1\n{last},1,1,1,1\n"
            );
            assert!(matches!(
                read_csv(csv.as_bytes()),
                Err(DataError::TimestampOrder { index: 1 })
            ));
        }
        struct Broken;
        impl Read for Broken {
            fn read(&mut self, _buffer: &mut [u8]) -> std::io::Result<usize> {
                Err(std::io::Error::other("test read failure"))
            }
        }
        assert!(matches!(read_csv(Broken), Err(DataError::Csv(_))));
    }
}
