import 'package:flutter/material.dart';
import 'logo_image.dart';
import 'server_egress.dart';

/// Render-only relay. Original logo URLs remain in the shared inventory.
/// Loaded logos are kept on the device, see [LogoStore].
class ServerImage {
  static Image network(
    String url, {
    Key? key,
    double? width,
    double? height,
    BoxFit? fit,
    int? cacheWidth,
    int? cacheHeight,
    Color? color,
    BlendMode? colorBlendMode,
    AlignmentGeometry alignment = Alignment.center,
    ImageErrorWidgetBuilder? errorBuilder,
    ImageLoadingBuilder? loadingBuilder,
    ImageFrameBuilder? frameBuilder,
    FilterQuality filterQuality = FilterQuality.medium,
    bool gaplessPlayback = false,
  }) => Image(
    image: ResizeImage.resizeIfNeeded(
      cacheWidth,
      cacheHeight,
      LogoImage(ServerEgress.imageUrl(url)),
    ),
    key: key,
    width: width,
    height: height,
    fit: fit,
    color: color,
    colorBlendMode: colorBlendMode,
    alignment: alignment,
    errorBuilder: errorBuilder,
    loadingBuilder: loadingBuilder,
    frameBuilder: frameBuilder,
    filterQuality: filterQuality,
    gaplessPlayback: gaplessPlayback,
  );
}
