"""A one-step hardware smoke must actually update an adapter parameter."""

import unittest

from run_qlora import validate_run_evidence, warmup_steps_for_run


class OneStepUpdateTests(unittest.TestCase):
    def test_nonfinite_gradients_updates_and_losses_cannot_mark_a_run_successful(self):
        for field in ("gradient", "change", "train_loss", "eval_loss"):
            for invalid in (float("nan"), float("inf")):
                with self.subTest(field=field, invalid=invalid):
                    values = {"gradient": 1.0, "change": 0.001, "train_loss": 2.0, "eval_loss": 2.2}
                    values[field] = invalid
                    with self.assertRaises(ValueError):
                        validate_run_evidence({"maxObservedGradientNorm": values["gradient"], "maxParameterChange": values["change"]},
                                              {"train_loss": values["train_loss"]}, {"eval_loss": values["eval_loss"]})

    def test_single_optimizer_step_has_nonzero_learning_rate_and_update(self):
        import torch
        from transformers import get_linear_schedule_with_warmup
        parameter = torch.nn.Parameter(torch.tensor([1.0]))
        optimizer = torch.optim.AdamW([parameter], lr=1e-4)
        schedule = get_linear_schedule_with_warmup(optimizer, num_warmup_steps=warmup_steps_for_run(1), num_training_steps=1)
        before = parameter.detach().clone()
        self.assertGreater(optimizer.param_groups[0]["lr"], 0)
        parameter.square().sum().backward()
        optimizer.step()
        schedule.step()
        self.assertGreater(float((parameter.detach() - before).abs().max()), 0)


if __name__ == "__main__":
    unittest.main()
