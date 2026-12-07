"""Shared Flow Matching perturbation and Euler integrator for SimVLA."""
import torch


def select_camera_views(pixel_values, image_mask):
    flat_images = pixel_values.flatten(0, 1)
    # None is the registered dense layout and avoids a host query for mask shape.
    view_mask = image_mask.bool() if image_mask is not None else None
    flat_mask = view_mask.flatten() if view_mask is not None else None
    valid_images = flat_images if flat_mask is None else flat_images[flat_mask]
    if valid_images.shape[0] == 0:
        raise ValueError("At least one image view must be valid.")
    return valid_images, view_mask, flat_mask


def restore_camera_slots(image_features, flat_mask, batch_size, view_count):
    patches, hidden_size = image_features.shape[1:]
    slots = image_features.new_zeros(batch_size * view_count, patches, hidden_size)
    slots[flat_mask] = image_features
    return slots.view(batch_size, view_count, patches, hidden_size)


def sample_flow_time(batch_size, device):
    beta_dist = torch.distributions.Beta(
        torch.tensor(1.5, device=device),
        torch.tensor(1.0, device=device),
        validate_args=False,
    )
    return beta_dist.sample((batch_size,)) * 0.999 + 0.001


def noisy_action_and_velocity(action_norm, t):
    noise = torch.randn_like(action_norm)
    t_expanded = t.view(-1, 1, 1)
    x_t = t_expanded * noise + (1 - t_expanded) * action_norm
    u_t = noise - action_norm
    return x_t, u_t


def sample_euler(predict, *, batch_size, chunk_size, action_dim, device, dtype, steps):
    """Integrate the velocity field from t=1 to t=0 with the original step order."""
    steps = max(1, int(steps))
    dt = -1.0 / steps

    x_t = torch.randn(batch_size, chunk_size, action_dim, device=device, dtype=dtype)
    t = 1.0

    while t > -dt / 2:
        t_tensor = torch.full((batch_size,), t, device=device, dtype=dtype)
        v_t = predict(action_with_noise=x_t, t=t_tensor)
        x_t = x_t + dt * v_t
        t = t + dt
    return x_t
