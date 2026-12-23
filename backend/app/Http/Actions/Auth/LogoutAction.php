<?php

namespace HiEvents\Http\Actions\Auth;

use Illuminate\Http\Response;
use Illuminate\Support\Facades\Auth;

class LogoutAction extends BaseAuthAction
{
    public function __invoke(): Response
    {
        Auth::logout();

        return (new Response([
            'message' => __('Logout Successful'),
        ]))
            ->withCookie($this->getExpiredAuthCookie());
    }
}
