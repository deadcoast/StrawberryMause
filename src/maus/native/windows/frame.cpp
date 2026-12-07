#include "native_support.h"
#include <mutex>
#include <unordered_set>

using namespace maus::nativewin;
struct MausFrameOpaque {
  DWORD owner = GetCurrentThreadId();
  GdiSession gd;
  MausFrameOptionsV1 options;
  std::vector<uint8_t> raster;
  std::unique_ptr<Gdiplus::Bitmap> bitmap;
  std::unique_ptr<Gdiplus::Graphics> graphics;
  std::wstring error;
  uint64_t timestamp = 0;
  bool valid = false;
  explicit MausFrameOpaque(MausFrameOptionsV1 value)
      : options(value), raster(size_t(value.width) * value.height * 4) {
    bitmap = std::make_unique<Gdiplus::Bitmap>(
        value.width, value.height, value.width * 4, PixelFormat32bppPARGB,
        raster.data());
    gd_check(bitmap->GetLastStatus(), L"Offscreen bitmap");
    graphics = std::make_unique<Gdiplus::Graphics>(bitmap.get());
    gd_check(graphics->GetLastStatus(), L"Offscreen graphics");
  }
  void render(const MausFrameSceneV1 &scene, const Body &body) {
    valid = false;
    require(scene.struct_bytes == sizeof(scene) &&
                scene.abi_version == MAUS_ABI_V1,
            L"Incompatible frame scene", MAUS_E_VERSION);
    require(!(scene.flags & ~MAUS_FRAME_HAS_LAST) &&
                !(scene.held_button_mask & ~7u),
            L"Invalid frame flags");
    auto trail =
        body.array<MausVisibleEventV1>(scene.trail, MAUS_FRAME_MAX_TRAIL);
    auto rings =
        body.array<MausVisibleEventV1>(scene.rings, MAUS_FRAME_MAX_RINGS);
    auto caption = body.text(scene.caption, 8192),
         footer = body.text(scene.footer, 8192);
    auto check_events = [&](const std::vector<MausVisibleEventV1> &events,
                            uint64_t age, bool ring) {
      uint64_t previous = 0;
      for (const auto &event : events) {
        validate_event(event);
        require(event.time_ms >= previous &&
                    event.time_ms <= scene.timestamp_ms &&
                    scene.timestamp_ms - event.time_ms <= age,
                L"Invalid frame event order/age");
        require(!ring || event.action == MAUS_CLICK ||
                    event.action == MAUS_RELEASE,
                L"Ring must be click or release");
        previous = event.time_ms;
      }
    };
    check_events(trail, 1000, false);
    check_events(rings, 350, true);
    if (scene.flags & MAUS_FRAME_HAS_LAST) {
      validate_event(scene.last_event);
      require(scene.last_event.time_ms <= scene.timestamp_ms,
              L"Future last frame event");
    }
    using namespace Gdiplus;
    auto point = [&](const MausVisibleEventV1 &event) {
      return PointF(
          static_cast<REAL>(std::min(double(options.width - 1),
                                     event.normalized_x * options.width)),
          static_cast<REAL>(std::min(double(options.height - 1),
                                     event.normalized_y * options.height)));
    };
    gd_check(graphics->Clear(Color(255, 21, 24, 32)), L"Clear frame");
    graphics->SetSmoothingMode(SmoothingModeAntiAlias);
    graphics->SetCompositingMode(CompositingModeSourceOver);
    Pen grid(Color(255, 44, 52, 67), 1.f), path(Color(255, 78, 205, 196), 2.f);
    for (int i = 1; i < 10; ++i) {
      const REAL x = static_cast<REAL>(double(i) * options.width / 10);
      const REAL y = static_cast<REAL>(double(i) * options.height / 10);
      graphics->DrawLine(&grid, x, 0.f, x, static_cast<REAL>(options.height));
      graphics->DrawLine(&grid, 0.f, y, static_cast<REAL>(options.width), y);
    }
    for (size_t i = 1; i < trail.size(); ++i)
      graphics->DrawLine(&path, point(trail[i - 1]), point(trail[i]));
    for (const auto &event : rings) {
      const double age = double(scene.timestamp_ms - event.time_ms) / 350;
      Pen ring(
          Color(static_cast<BYTE>(std::lround(255 * (1 - age))), 255, 107, 107),
          2.f);
      const REAL radius = static_cast<REAL>(9 + age * 15);
      const auto p = point(event);
      graphics->DrawEllipse(&ring, p.X - radius, p.Y - radius, radius * 2,
                            radius * 2);
    }
    if (scene.flags & MAUS_FRAME_HAS_LAST) {
      const auto p = point(scene.last_event);
      const Color color = scene.held_button_mask ? Color(255, 255, 107, 107)
                                                 : Color(255, 243, 244, 246);
      Pen marker(color, 2.f);
      SolidBrush fill(color);
      graphics->FillEllipse(&fill, p.X - 4, p.Y - 4, 8.f, 8.f);
      graphics->DrawEllipse(&marker, p.X - 4, p.Y - 4, 8.f, 8.f);
      graphics->DrawEllipse(&marker, p.X - 8, p.Y - 8, 16.f, 16.f);
      graphics->DrawLine(&marker, p.X - 12, p.Y, p.X + 12, p.Y);
      graphics->DrawLine(&marker, p.X, p.Y - 12, p.X, p.Y + 12);
    }
    const double scale =
        std::max(.5, std::min(options.width / 640., options.height / 360.));
    Font font(L"Segoe UI",
              static_cast<REAL>(std::max(8., std::round(12 * scale))),
              FontStyleRegular, UnitPixel);
    gd_check(font.GetLastStatus(), L"Frame font");
    SolidBrush text(Color(255, 243, 244, 246));
    StringFormat format;
    format.SetAlignment(StringAlignmentNear);
    format.SetLineAlignment(StringAlignmentNear);
    format.SetFormatFlags(StringFormatFlagsNoWrap);
    graphics->DrawString(caption.data(), static_cast<INT>(caption.size()),
                         &font,
                         RectF(10, 5, static_cast<REAL>(options.width - 20),
                               static_cast<REAL>(25 * scale)),
                         &format, &text);
    graphics->DrawString(footer.data(), static_cast<INT>(footer.size()), &font,
                         RectF(10,
                               static_cast<REAL>(options.height - 25 * scale),
                               static_cast<REAL>(options.width - 20),
                               static_cast<REAL>(20 * scale)),
                         &format, &text);
    graphics->Flush(FlushIntentionSync);
    gd_check(graphics->GetLastStatus(), L"Render frame");
    timestamp = scene.timestamp_ms;
    valid = true;
  }
};
namespace {
std::mutex frame_mutex;
std::unordered_set<MausFrameHandle> frames;
thread_local std::wstring frame_error;
MausFrameOpaque &frame(MausFrameHandle handle) {
  std::lock_guard<std::mutex> lock(frame_mutex);
  require(handle && frames.count(handle), L"Invalid frame handle",
          MAUS_E_CLOSED);
  require(handle->owner == GetCurrentThreadId(), L"Wrong frame owner thread",
          MAUS_E_THREAD);
  return *handle;
}
template <class Function>
MausResult guarded(MausFrameHandle handle, Function work) noexcept {
  try {
    work();
    return MAUS_OK;
  } catch (const Error &error) {
    frame_error = error.message;
    std::lock_guard<std::mutex> lock(frame_mutex);
    if (handle && frames.count(handle) && handle->owner == GetCurrentThreadId())
      handle->error = error.message;
    return error.result;
  } catch (const std::bad_alloc &) {
    frame_error = L"Native frame allocation failed";
    return MAUS_E_CAPACITY;
  } catch (...) {
    frame_error = L"Unexpected native frame failure";
    return MAUS_E_INTERNAL;
  }
}
} // namespace
extern "C" {
MAUS_API MausResult MAUS_CALL maus_frame_create(
    const MausFrameOptionsV1 *options, MausFrameHandle *output) noexcept {
  if (output)
    *output = nullptr;
  return guarded(nullptr, [&] {
    require(output && options, L"Missing frame options/output");
    require(options->struct_bytes == sizeof(*options) &&
                options->abi_version == MAUS_ABI_V1,
            L"Invalid frame options version", MAUS_E_VERSION);
    require(options->width >= 16 && options->width <= 4096 &&
                options->width % 2 == 0 && options->height >= 16 &&
                options->height <= 4096 && options->height % 2 == 0 &&
                !options->reserved &&
                (options->pixel_format == MAUS_RGB8 ||
                 options->pixel_format == MAUS_RGBA8_STRAIGHT),
            L"Invalid frame dimensions/format");
    const uint64_t bytes = uint64_t(options->width) * options->height * 4;
    require(!options->max_owned_raster_bytes ||
                bytes <= options->max_owned_raster_bytes,
            L"Frame raster exceeds configured allocation", MAUS_E_CAPACITY);
    auto result = std::make_unique<MausFrameOpaque>(*options);
    {
      std::lock_guard<std::mutex> lock(frame_mutex);
      frames.insert(result.get());
    }
    *output = result.release();
  });
}
MAUS_API MausResult MAUS_CALL maus_frame_render(MausFrameHandle handle,
                                                const MausFrameSceneV1 *scene,
                                                uint32_t bytes) noexcept {
  return guarded(handle, [&] {
    auto &item = frame(handle);
    item.valid = false;
    Body body(scene, bytes);
    item.render(body.pod<MausFrameSceneV1>(), body);
  });
}
MAUS_API MausResult MAUS_CALL
maus_frame_get_info(MausFrameHandle handle, MausFrameInfoV1 *info) noexcept {
  return guarded(handle, [&] {
    auto &item = frame(handle);
    output_header(info);
    require(item.valid, L"No successfully rendered frame", MAUS_E_BUSY);
    const uint32_t stride =
        item.options.width * (item.options.pixel_format == MAUS_RGB8 ? 3 : 4);
    *info = {sizeof(*info),
             MAUS_ABI_V1,
             item.options.width,
             item.options.height,
             stride,
             item.options.pixel_format,
             uint64_t(stride) * item.options.height,
             item.timestamp,
             item.raster.size()};
  });
}
MAUS_API MausResult MAUS_CALL maus_frame_copy(MausFrameHandle handle,
                                              void *pixels, uint64_t capacity,
                                              uint64_t *written) noexcept {
  if (written)
    *written = 0;
  return guarded(handle, [&] {
    auto &item = frame(handle);
    require(written, L"Missing written byte count");
    require(item.valid, L"No successfully rendered frame", MAUS_E_BUSY);
    const size_t channels = item.options.pixel_format == MAUS_RGB8 ? 3 : 4;
    const size_t count = size_t(item.options.width) * item.options.height;
    require(capacity >= count * channels, L"Frame output buffer too small",
            MAUS_E_BUFFER);
    require(pixels != nullptr, L"Missing frame output buffer");
    auto *output = static_cast<uint8_t *>(pixels);
    for (size_t i = 0; i < count; ++i) {
      output[i * channels] = item.raster[i * 4 + 2];
      output[i * channels + 1] = item.raster[i * 4 + 1];
      output[i * channels + 2] = item.raster[i * 4];
      if (channels == 4)
        output[i * 4 + 3] = item.raster[i * 4 + 3];
    }
    *written = count * channels;
  });
}
MAUS_API MausResult MAUS_CALL
maus_frame_copy_error(MausFrameHandle handle, uint16_t *output,
                      uint32_t capacity, uint32_t *required) noexcept {
  if (!handle)
    return copy_error(frame_error, output, capacity, required);
  MausResult result = MAUS_OK;
  auto status = guarded(handle, [&] {
    result = copy_error(frame(handle).error, output, capacity, required);
  });
  return status == MAUS_OK ? result : status;
}
MAUS_API MausResult MAUS_CALL
maus_frame_destroy(MausFrameHandle *handle) noexcept {
  if (!handle)
    return MAUS_E_ARGUMENT;
  if (!*handle)
    return MAUS_OK;
  return guarded(*handle, [&] {
    auto &item = frame(*handle);
    {
      std::lock_guard<std::mutex> lock(frame_mutex);
      frames.erase(&item);
    }
    delete &item;
    *handle = nullptr;
  });
}
}
