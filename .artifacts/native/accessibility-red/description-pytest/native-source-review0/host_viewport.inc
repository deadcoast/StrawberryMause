  case MAUS_UPDATE_VIEWPORT: {
    const auto requested = body.pod<MausViewportV1>();
    timeline->viewport(requested);
    const auto accepted = timeline->viewport_value();
    // A queued WM_SIZE can expire during a document edit. Reconcile the actual
    // width under the current identity; matching widths never echo a reply.
    if (accepted.physical_width != requested.physical_width) {
      const auto result = command(
          MAUS_COMMAND_VIEWPORT,
          MausViewportCommandV1{context(MAUS_SOURCE_SYSTEM), accepted});
      require(result == MAUS_OK, L"Viewport acknowledgement failed", result);
    }
    break;
  }
