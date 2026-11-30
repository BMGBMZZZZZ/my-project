//! What every component table has in common.

use std::collections::HashSet;
use std::fmt;

/// What a column holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ColumnKind {
    /// Floating-point numbers; NaN stands for "not given".
    Float,
    /// Integers: row labels of other tables, counts.
    Int,
    /// Flags.
    Bool,
    /// Text that may be absent.
    Text,
}

impl fmt::Display for ColumnKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            ColumnKind::Float => "a number",
            ColumnKind::Int => "an integer",
            ColumnKind::Bool => "true or false",
            ColumnKind::Text => "text",
        })
    }
}

/// A column of values, on its way into or out of a table.
#[derive(Debug, Clone, PartialEq)]
pub enum Column {
    /// See [`ColumnKind::Float`].
    Float(Vec<f64>),
    /// See [`ColumnKind::Int`].
    Int(Vec<i64>),
    /// See [`ColumnKind::Bool`].
    Bool(Vec<bool>),
    /// See [`ColumnKind::Text`].
    Text(Vec<Option<String>>),
}

impl Column {
    /// Number of values.
    pub fn len(&self) -> usize {
        match self {
            Column::Float(values) => values.len(),
            Column::Int(values) => values.len(),
            Column::Bool(values) => values.len(),
            Column::Text(values) => values.len(),
        }
    }

    /// Whether the column has no values.
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

/// What a column holds when its source does not carry it.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Fill {
    /// Nothing: the source has to carry the column.
    Required,
    /// This number in every row (NaN for "not given").
    Float(f64),
    /// This integer in every row.
    Int(i64),
    /// This flag in every row.
    Bool(bool),
    /// No text in any row.
    NoText,
}

impl Fill {
    /// A column of `rows` values, or `None` if the column is required.
    pub fn column(self, rows: usize) -> Option<Column> {
        match self {
            Fill::Required => None,
            Fill::Float(value) => Some(Column::Float(vec![value; rows])),
            Fill::Int(value) => Some(Column::Int(vec![value; rows])),
            Fill::Bool(value) => Some(Column::Bool(vec![value; rows])),
            Fill::NoText => Some(Column::Text(vec![None; rows])),
        }
    }
}

/// Name, kind and default of one column of a table.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ColumnSpec {
    /// The name of the column, as in pandapower.
    pub name: &'static str,
    /// What the column holds.
    pub kind: ColumnKind,
    /// What it holds when a source does not carry it.
    pub fill: Fill,
}

/// A column that a table cannot take.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ColumnError {
    /// The table has no column of that name.
    Unknown {
        /// The table.
        table: &'static str,
        /// The name that was asked for.
        column: String,
    },
    /// The table has the column, with another kind of values.
    WrongKind {
        /// The table.
        table: &'static str,
        /// The column.
        column: String,
        /// What the column holds.
        expected: ColumnKind,
    },
}

impl fmt::Display for ColumnError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ColumnError::Unknown { table, column } => {
                write!(f, "table {table} has no column {column}")
            }
            ColumnError::WrongKind {
                table,
                column,
                expected,
            } => {
                write!(f, "column {table}.{column} holds {expected}")
            }
        }
    }
}

impl std::error::Error for ColumnError {}

/// A table that is not well formed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TableError {
    /// A column is not as long as the index.
    Length {
        /// The table.
        table: &'static str,
        /// The column.
        column: &'static str,
        /// Number of rows, by the index.
        rows: usize,
        /// Number of values in the column.
        found: usize,
    },
    /// Two rows have the same label.
    DuplicateIndex {
        /// The table.
        table: &'static str,
        /// The label.
        index: i64,
    },
}

impl fmt::Display for TableError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            TableError::Length {
                table,
                column,
                rows,
                found,
            } => {
                write!(
                    f,
                    "column {table}.{column} has {found} values for {rows} rows"
                )
            }
            TableError::DuplicateIndex { table, index } => {
                write!(f, "table {table} has the row label {index} more than once")
            }
        }
    }
}

impl std::error::Error for TableError {}

/// A component table: an index of row labels and one vector per column.
///
/// Readers and writers work through this trait, so that a file format is
/// written once for all tables. Code that computes reads the fields.
pub trait Table: Default + fmt::Debug {
    /// The name of the table, as in pandapower.
    const NAME: &'static str;
    /// The columns, in the order of the fields.
    const COLUMNS: &'static [ColumnSpec];

    /// The row labels.
    fn index(&self) -> &[i64];

    /// Replaces the row labels.
    fn set_index(&mut self, index: Vec<i64>);

    /// Replaces a column.
    fn set_column(&mut self, name: &str, column: Column) -> Result<(), ColumnError>;

    /// A copy of a column, or `None` if the table has none of that name.
    fn column(&self, name: &str) -> Option<Column>;

    /// Number of rows.
    fn len(&self) -> usize {
        self.index().len()
    }

    /// Whether the table has no rows.
    fn is_empty(&self) -> bool {
        self.index().is_empty()
    }

    /// Checks that every column is as long as the index and that no row label
    /// occurs twice.
    fn validate(&self) -> Result<(), TableError> {
        let rows = self.len();
        for spec in Self::COLUMNS {
            let found = self.column(spec.name).map_or(0, |column| column.len());
            if found != rows {
                return Err(TableError::Length {
                    table: Self::NAME,
                    column: spec.name,
                    rows,
                    found,
                });
            }
        }
        let mut seen = HashSet::with_capacity(rows);
        for &index in self.index() {
            if !seen.insert(index) {
                return Err(TableError::DuplicateIndex {
                    table: Self::NAME,
                    index,
                });
            }
        }
        Ok(())
    }
}

/// Defines a table: a struct with an `index` and one public vector per
/// column, and its [`Table`] implementation.
macro_rules! table {
    (
        $(#[$meta:meta])*
        $name:ident, $table:literal, {
            $( $(#[$column_meta:meta])* $column:ident : $kind:ident = $fill:expr ),* $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Default, PartialEq)]
        pub struct $name {
            /// Row labels: the index of the pandapower table.
            pub index: Vec<i64>,
            $( $(#[$column_meta])* pub $column: table!(@vector $kind), )*
        }

        impl $crate::Table for $name {
            const NAME: &'static str = $table;
            const COLUMNS: &'static [$crate::ColumnSpec] = &[
                $( $crate::ColumnSpec { name: stringify!($column), kind: $crate::ColumnKind::$kind, fill: $fill }, )*
            ];

            fn index(&self) -> &[i64] {
                &self.index
            }

            fn set_index(&mut self, index: Vec<i64>) {
                self.index = index;
            }

            fn set_column(&mut self, name: &str, column: $crate::Column) -> Result<(), $crate::ColumnError> {
                $(
                    if name == stringify!($column) {
                        return match column {
                            $crate::Column::$kind(values) => {
                                self.$column = values;
                                Ok(())
                            }
                            _ => Err($crate::ColumnError::WrongKind {
                                table: $table,
                                column: name.to_owned(),
                                expected: $crate::ColumnKind::$kind,
                            }),
                        };
                    }
                )*
                Err($crate::ColumnError::Unknown { table: $table, column: name.to_owned() })
            }

            fn column(&self, name: &str) -> Option<$crate::Column> {
                $(
                    if name == stringify!($column) {
                        return Some($crate::Column::$kind(self.$column.clone()));
                    }
                )*
                None
            }
        }
    };
    (@vector Float) => { Vec<f64> };
    (@vector Int) => { Vec<i64> };
    (@vector Bool) => { Vec<bool> };
    (@vector Text) => { Vec<Option<String>> };
}
