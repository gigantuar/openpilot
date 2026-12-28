# EGM96 geoid grid

`egm96_30min.bin` holds the EGM96 geoid height (sea level relative to the WGS 84 ellipsoid) on a 0.5° grid. The OwnTracks reporter uses it to turn the GPS receiver's ellipsoid height into altitude above sea level.

- Model: EGM96, by the U.S. National Geospatial-Intelligence Agency (U.S. government work).
- Built from GeographicLib's `egm96-15.pgm` (EGM96 on a 15-minute grid, from `egm96-15.tar.bz2`, sha256 `8b1ebad1ebae0a045502d0edb9cc51553da1d3914f01e07470c11b3bed75048e`), keeping every second point.
- Format: zlib-compressed little-endian int16, height in centimeters, in 361 rows (latitude 90° to -90°) by 720 columns (longitude 0° to 359.5° east). Each row is stored as differences from the previous column, with the first column as is.
- Accuracy of bilinear interpolation on this grid against the 15-minute grid: within 0.2 m for 95% of the world, within 1.3 m everywhere in the contiguous United States and southern Canada, and at most about 3 m in a few mountain areas. EGM96 is a fixed model, so the file never needs updating.
