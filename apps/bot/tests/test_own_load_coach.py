from __future__ import annotations

import unittest

from app.coach import format_bike, format_fatigue, format_feedback, format_load, format_power


SYNC = {
    "received_at": "2026-09-09T08:00:00+00:00",
    "payload": {
        "generated_at": "2026-09-09T10:00:00+02:00",
        "summary": {
            "activities": [
                {
                    "date": "2026-09-06",
                    "name": "Getafe Ciclismo en ruta",
                    "sport": "cycling",
                    "km": 67.05,
                    "duration_s": 7782,
                    "hours": 2.16,
                    "avg_speed_kmh": 31.0,
                    "avg_hr": 116,
                    "avg_power": 173,
                    "normalized_power": 226,
                    "training_effect": 2.3,
                    "tss": 102.2,
                    "tss_method": "power",
                    "intensity_factor": 0.69,
                    "variability_index": 1.31,
                },
                {
                    "date": "2026-09-05",
                    "name": "Salida larga",
                    "sport": "cycling",
                    "km": 108.5,
                    "duration_s": 14310,
                    "tss": 189.9,
                    "tss_method": "power",
                    "intensity_factor": 0.69,
                    "variability_index": 1.29,
                },
                {
                    "date": "2026-09-07",
                    "name": "Rodaje",
                    "sport": "running",
                    "km": 7.0,
                    "duration_s": 2200,
                    "avg_hr": 140,
                    "tss": 40.0,
                    "tss_method": "hr",
                },
            ],
            "week": {"hours": 2.2, "km": 67.1},
            "sports": {
                "running": {"sessions_7d": 1, "km_7d": 7.0, "hours_7d": 0.6},
                "cycling": {
                    "sessions_120d": 2,
                    "sessions_28d": 2,
                    "sessions_7d": 2,
                    "km_28d": 175.6,
                    "km_7d": 175.6,
                    "hours_28d": 6.1,
                    "hours_7d": 6.1,
                    "latest": {
                        "date": "2026-09-06",
                        "sport": "cycling",
                        "km": 67.05,
                        "duration_s": 7782,
                        "avg_speed_kmh": 31.0,
                        "avg_power": 173,
                        "normalized_power": 226,
                    },
                    "longest": {
                        "date": "2026-09-05",
                        "sport": "cycling",
                        "km": 108.5,
                        "duration_s": 14310,
                        "avg_speed_kmh": 27.3,
                    },
                },
                "strength": {"sessions_7d": 0, "hours_7d": 0},
            },
            "fatigue": {
                "level": "media",
                "hours_7d": 6.7,
                "weekly_avg_hours_28d": 5.0,
                "acute_chronic_ratio": 1.2,
                "hard_sessions_7d": 1,
                "days_since_rest": 2,
            },
        },
        "wellness": {"effective": {
            "ctl": {"value": 10.4, "source": "trainer"},
            "atl": {"value": 42.7, "source": "trainer"},
            "tsb": {"value": -25.4, "source": "trainer"},
        }},
        "training_load": {"provider": "trainer", "ftp_w": 281, "ftp_source": "profile",
                          "lthr_bpm": 165, "lthr_source": "profile"},
    },
}

class OwnLoadCoachTests(unittest.TestCase):
    """TSS / IF / VI and CTL / ATL / TSB now come from the user's own sync, not a WattWise snapshot."""

    def test_feedback_uses_the_activity_tss(self) -> None:
        answer = format_feedback(SYNC, profile={"profile": {"ftp": 281}},
                                 activity=SYNC["payload"]["summary"]["activities"][0])
        self.assertIn("Conclusion: Dia exigente", answer)
        self.assertIn("el TSS confirma una carga ciclista significativa", answer)
        self.assertNotIn("Wattwise", answer)

    def test_running_feedback_does_not_attach_cycling_metric(self) -> None:
        answer = format_feedback(SYNC, activity=SYNC["payload"]["summary"]["activities"][2])
        self.assertNotIn("TSS confirma", answer)

    def test_bike_load_and_fatigue_surface_own_metrics(self) -> None:
        bike = format_bike(SYNC)
        self.assertIn("Carga ultima bici: TSS 102.2", bike)
        self.assertIn("VI 1.31 (esfuerzo variable)", bike)
        self.assertIn("FTP usado para TSS: 281 W (perfil); umbral de pulso 165 ppm", bike)
        self.assertIn("TSS 7d (todos los deportes): 332.1 en 3 sesiones", format_load(SYNC))
        self.assertIn("balance TSB -25.4", format_fatigue(SYNC))

    def test_dedicated_command_explains_metrics(self) -> None:
        answer = format_power(SYNC, {"profile": {"ftp": 281}})
        self.assertIn("Analisis de potencia y carga", answer)
        self.assertIn("Ultimos 7 dias en bici: 2 sesiones con TSS, total 292.1", answer)
        self.assertIn("carga reciente alta", answer)

    def test_without_tss_explains_what_is_missing(self) -> None:
        bare = {"payload": {"summary": {"activities": [{"date": "2026-09-06", "sport": "cycling", "km": 30}]}}}
        self.assertIn("Revisa el FTP y el umbral de pulso", format_power(bare))
        self.assertNotIn("Estado de carga", format_fatigue({"payload": {"summary": {"fatigue": {}}}}))


if __name__ == "__main__":
    unittest.main()
