import unittest

from server import Store


class StoreTests(unittest.TestCase):
    def test_current_capability_objects_are_classified(self):
        store = Store()
        store._update_models([
            {
                "id": "model-1",
                "publicName": "Current model",
                "capabilities": {
                    "inputCapabilities": {"text": True, "image": True},
                    "outputCapabilities": {
                        "text": True,
                        "image": {"aspectRatios": ["1:1"]},
                    },
                },
            }
        ])

        self.assertEqual(store.text_models, {"Current model": "model-1"})
        self.assertEqual(store.image_models, {"Current model": "model-1"})
        self.assertEqual(store.vision_models, ["Current model"])

    def test_legacy_capability_arrays_remain_supported(self):
        store = Store()
        store._update_models([
            {
                "id": "model-2",
                "publicName": "Legacy model",
                "capabilities": {
                    "inputCapabilities": ["text", "image"],
                    "outputCapabilities": ["text"],
                },
            }
        ])

        self.assertEqual(store.text_models, {"Legacy model": "model-2"})
        self.assertEqual(store.image_models, {})
        self.assertEqual(store.vision_models, ["Legacy model"])

    def test_consumed_v3_token_is_not_readded_by_extension_push(self):
        store = Store()
        token = "x" * 32
        payload = {
            "v3_tokens": [
                {"token": token, "action": "chat_submit", "age_ms": 0}
            ]
        }

        store.push(payload)
        self.assertEqual(store.pop_v3_token(), token)

        store.push(payload)
        self.assertIsNone(store.pop_v3_token())


if __name__ == "__main__":
    unittest.main()
