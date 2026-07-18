# solar-prediction Specification

## Purpose

Predict the Sun's topocentric azimuth/elevation for the surveyed site using
the USNO low-precision series (standard library only), enabling a fully
GPS- and network-independent celestial cross-check channel
(`solar_elevation_residual`) when an optical sensor is attached.

## Requirements

### Requirement: Position computation

The system SHALL compute solar azimuth (degrees clockwise from true north),
elevation, declination, and hour angle from an aware datetime and site
coordinates, accurate to well under 0.5 degrees over the current century.

#### Scenario: Equinox sanity

- **GIVEN** the March 2026 equinox at latitude 0, longitude 0
- **WHEN** the position is computed near solar noon
- **THEN** declination is within 0.5 deg of zero and peak elevation exceeds
  85 deg

### Requirement: Input validation

The system SHALL raise `ConfigError` for naive datetimes and out-of-range
coordinates rather than guessing a timezone — an unnoticed timezone
assumption is precisely the failure class this project exists to catch.

#### Scenario: Naive datetime rejected

- **GIVEN** a datetime without tzinfo
- **WHEN** a solar position is requested
- **THEN** `ConfigError` is raised

### Requirement: Residual helper

The system SHALL expose observed-minus-predicted elevation as the
`solar_elevation_residual` input, returning exactly zero for an observation
equal to the prediction.

#### Scenario: Perfect observation yields zero residual

- **GIVEN** an observed elevation equal to the model's prediction
- **WHEN** the residual is computed
- **THEN** the result is 0.0
