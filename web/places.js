// The places the "Suggest two places" button picks from: well-known public places in
// Los Angeles County (landmarks, big corners, malls, piers), never homes. Each is written
// the way you'd say it on the phone. They're grouped by area, and both places of a
// suggestion come from the same area, so the suggested tow is a local one.

export const AREAS = [
  {
    area: "Downtown and Hollywood",
    places: [
      "Dodger Stadium",
      "Union Station in downtown LA",
      "the Walt Disney Concert Hall",
      "Sunset and Vine",
      "Hollywood and Highland",
      "the Griffith Observatory",
      "the Hollywood Bowl",
      "Echo Park Lake",
      "Wilshire and Vermont",
      "Pico and Western",
    ],
  },
  {
    area: "Mid-City and the Westside",
    places: [
      "the Santa Monica Pier",
      "the Venice Beach Boardwalk",
      "the Getty Center",
      "The Grove",
      "the Beverly Center",
      "Westfield Century City",
      "LACMA on Wilshire",
      "Venice and Lincoln",
    ],
  },
  {
    area: "The Valley",
    places: [
      "Universal CityWalk",
      "the Burbank Town Center",
      "the Sherman Oaks Galleria",
      "Ventura and Van Nuys",
      "Cal State Northridge",
      "the Glendale Galleria",
    ],
  },
  {
    area: "Pasadena",
    places: [
      "the Rose Bowl",
      "Pasadena City Hall",
      "the Huntington Library in San Marino",
      "Santa Anita Park in Arcadia",
      "Colorado and Lake in Pasadena",
    ],
  },
  {
    area: "The South Bay",
    places: [
      "SoFi Stadium",
      "the Manhattan Beach Pier",
      "the Hermosa Beach Pier",
      "the Redondo Beach Pier",
      "the Del Amo Fashion Center in Torrance",
    ],
  },
  {
    area: "Long Beach",
    places: [
      "the Aquarium of the Pacific in Long Beach",
      "the Queen Mary",
      "Shoreline Village in Long Beach",
      "Cal State Long Beach",
    ],
  },
];
