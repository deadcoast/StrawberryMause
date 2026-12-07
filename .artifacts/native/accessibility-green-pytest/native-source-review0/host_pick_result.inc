  case MAUS_UPDATE_PICK_RESULT: {
    auto value = body.pod<MausPickResultV1>();
    if (value.surface == MAUS_SURFACE_TIMELINE)
      timeline->pick(identity, value);
    else if (value.surface == MAUS_SURFACE_OVERLAY) {
      const auto result = overlay->pick_result(identity, value);
      require(result == MAUS_OK, L"Overlay pick failed", result);
    }
    else
      throw Error(MAUS_E_ARGUMENT, L"Unknown pick surface");
    break;
  }
