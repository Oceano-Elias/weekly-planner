"""Native PyTorch implementation of the Big-LaMa generator.

Why not ``simple-lama-inpainting`` or ``iopaint``? Both ship LaMa as a TorchScript
archive. Recent PyTorch releases removed ``torch.jit.load``, and both packages pin
NumPy 1.x / Pillow 9.x, which cannot coexist with ``mflux``. Re-implementing the
generator removes those constraints, avoids unpickling, and lets us control where
the FFTs run (see ``fft_on_cpu``).

Module names mirror the original checkpoint so its state dict loads with
``strict=True``. Architecture: Suvorov et al., "Resolution-robust Large Mask
Inpainting with Fourier Convolutions" (Apache-2.0).
"""

from __future__ import annotations

import torch
from torch import nn


class FourierUnit(nn.Module):
    def __init__(self, channels: int) -> None:
        super().__init__()
        self.conv_layer = nn.Conv2d(channels * 2, channels * 2, 1, bias=False)
        self.bn = nn.BatchNorm2d(channels * 2)
        self.fft_on_cpu = False

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        batch, channels, height, width = x.shape
        device = x.device

        src = x.cpu() if self.fft_on_cpu else x
        freq = torch.fft.rfftn(src, dim=(-2, -1), norm="ortho")
        freq = torch.stack((freq.real, freq.imag), dim=2).to(device)
        freq = freq.reshape(batch, channels * 2, height, width // 2 + 1)

        freq = torch.relu(self.bn(self.conv_layer(freq)))

        freq = freq.reshape(batch, channels, 2, height, width // 2 + 1)
        if self.fft_on_cpu:
            freq = freq.cpu()
        spectrum = torch.complex(freq[:, :, 0].contiguous(), freq[:, :, 1].contiguous())
        out = torch.fft.irfftn(spectrum, s=(height, width), dim=(-2, -1), norm="ortho")
        return out.to(device)


class SpectralTransform(nn.Module):
    def __init__(self, in_channels: int, out_channels: int) -> None:
        super().__init__()
        hidden = out_channels // 2
        self.conv1 = nn.Sequential(
            nn.Conv2d(in_channels, hidden, 1, bias=False),
            nn.BatchNorm2d(hidden),
            nn.ReLU(inplace=True),
        )
        self.fu = FourierUnit(hidden)
        self.conv2 = nn.Conv2d(hidden, out_channels, 1, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.conv1(x)
        return self.conv2(x + self.fu(x))


def _conv(in_channels: int, out_channels: int, kernel: int, stride: int, padding: int) -> nn.Conv2d:
    return nn.Conv2d(
        in_channels, out_channels, kernel, stride, padding, bias=False, padding_mode="reflect"
    )


class FFC(nn.Module):
    """Fast Fourier Convolution with separate local and global branches."""

    def __init__(self, in_l: int, in_g: int, out_l: int, out_g: int, kernel: int, stride: int, padding: int) -> None:
        super().__init__()
        self.convl2l = _conv(in_l, out_l, kernel, stride, padding)
        self.convl2g = _conv(in_l, out_g, kernel, stride, padding) if out_g else None
        self.convg2l = _conv(in_g, out_l, kernel, stride, padding) if in_g else None
        self.convg2g = SpectralTransform(in_g, out_g) if in_g and out_g else None

    def forward(self, x_l: torch.Tensor, x_g: torch.Tensor | None):
        out_l = self.convl2l(x_l)
        if self.convg2l is not None:
            out_l = out_l + self.convg2l(x_g)
        out_g = None
        if self.convl2g is not None:
            out_g = self.convl2g(x_l)
            if self.convg2g is not None:
                out_g = out_g + self.convg2g(x_g)
        return out_l, out_g


class FFCBlock(nn.Module):
    def __init__(
        self, in_l: int, in_g: int, out_l: int, out_g: int, kernel: int = 3, stride: int = 1, padding: int = 1
    ) -> None:
        super().__init__()
        self.ffc = FFC(in_l, in_g, out_l, out_g, kernel, stride, padding)
        self.bn_l = nn.BatchNorm2d(out_l)
        self.bn_g = nn.BatchNorm2d(out_g) if out_g else None

    def forward(self, x):
        x_l, x_g = x
        x_l, x_g = self.ffc(x_l, x_g)
        x_l = torch.relu(self.bn_l(x_l))
        if x_g is not None:
            x_g = torch.relu(self.bn_g(x_g))
        return x_l, x_g


class FFCResBlock(nn.Module):
    def __init__(self, local: int, global_: int) -> None:
        super().__init__()
        self.conv1 = FFCBlock(local, global_, local, global_)
        self.conv2 = FFCBlock(local, global_, local, global_)

    def forward(self, x):
        y_l, y_g = self.conv2(self.conv1(x))
        return x[0] + y_l, x[1] + y_g


class _PadInput(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.pad = nn.ReflectionPad2d(3)

    def forward(self, x: torch.Tensor):
        return self.pad(x), None


class _Concat(nn.Module):
    def forward(self, x):
        return torch.cat(x, dim=1)


class LamaGenerator(nn.Module):
    """Big-LaMa: 3 downsampling stages, 18 FFC residual blocks, 3 upsampling stages."""

    def __init__(self) -> None:
        super().__init__()
        layers: list[nn.Module] = [
            _PadInput(),
            FFCBlock(4, 0, 64, 0, kernel=7, padding=0),
            FFCBlock(64, 0, 128, 0, stride=2),
            FFCBlock(128, 0, 256, 0, stride=2),
            FFCBlock(256, 0, 128, 384, stride=2),
        ]
        layers += [FFCResBlock(128, 384) for _ in range(18)]
        layers.append(_Concat())
        for channels in (512, 256, 128):
            layers += [
                nn.ConvTranspose2d(channels, channels // 2, 3, stride=2, padding=1, output_padding=1),
                nn.BatchNorm2d(channels // 2),
                nn.ReLU(inplace=True),
            ]
        layers += [nn.ReflectionPad2d(3), nn.Conv2d(64, 3, 7), nn.Sigmoid()]
        self.model = nn.Sequential(*layers)

    def set_fft_on_cpu(self, enabled: bool) -> None:
        for module in self.modules():
            if isinstance(module, FourierUnit):
                module.fft_on_cpu = enabled

    def forward(self, image: torch.Tensor, mask: torch.Tensor) -> torch.Tensor:
        """``image`` is Bx3xHxW in [0, 1]; ``mask`` is Bx1xHxW with 1 = fill. H and W must be multiples of 8."""
        predicted = self.model(torch.cat((image * (1 - mask), mask), dim=1))
        return mask * predicted + (1 - mask) * image
